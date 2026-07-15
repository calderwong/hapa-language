"""Release acceptance for the complete C01 first-Card story.

The fixtures remain candidate content.  These tests certify runtime behavior,
privacy, custody, and adapter parity; they do not certify Japanese truth,
community authority, pedagogy, or teaching effectiveness.
"""

from __future__ import annotations

import copy
import hashlib
import http.client
import io
import json
import select
import shutil
import subprocess
import tempfile
import threading
import unittest
from pathlib import Path

from hapa_language.api import create_server
from hapa_language.cli import main as cli_main
from hapa_language.domain import LESSON_STAGE_IDS
from hapa_language.events import IdentitySidecar, canonical_json
from hapa_language.service import (
    HapaLanguageService,
    LINEAGE_ACTION_COMMAND_SCHEMA,
)
from hapa_language.storage import scan_public_payload
from hapa_language.sync import (
    HypercoreSidecar,
    build_card_bundle,
    reconstruct_selected_bundles,
)


ROOT = Path(__file__).resolve().parents[1]
APP_JS = ROOT / "web" / "app.js"
INDEX_HTML = ROOT / "web" / "index.html"
HYPERCORE_SCRIPT = ROOT / "sidecar" / "hypercore.mjs"
DIMENSION_ORDER = (
    "concept",
    "sense",
    "construction",
    "pronunciation",
    "gesture",
    "residual",
)


class DeterministicSigner:
    key_id = "test:first-card-e2e"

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


def mastery(value=0.7, *, include_teach_back=False):
    dimensions = [
        "recognition",
        "production",
        "conceptual_interpretation",
        "confidence",
    ]
    if include_teach_back:
        dimensions.append("teach_back")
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
        for name in dimensions
    }


class FirstCardEndToEndTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.state_root = Path(self.temporary.name) / "state"
        self.service = HapaLanguageService(
            data_root=ROOT / "data",
            state_root=self.state_root,
            identity_signer=DeterministicSigner(),
            sync_runtime=None,
        )
        self.server = create_server(port=0, service=self.service)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.host = "127.0.0.1:%d" % self.server.bind_port

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=2)
        self.temporary.cleanup()

    def request(self, method, path, body=None, key=None):
        connection = http.client.HTTPConnection(
            "127.0.0.1", self.server.bind_port, timeout=5
        )
        headers = {
            "Host": self.host,
            "Authorization": "Bearer " + self.server.api_token,
        }
        encoded = None
        if body is not None:
            encoded = json.dumps(body).encode("utf-8")
            headers["Content-Type"] = "application/json"
        if key is not None:
            headers["Idempotency-Key"] = key
        connection.request(method, path, body=encoded, headers=headers)
        response = connection.getresponse()
        raw = response.read()
        result = response.status, dict(response.getheaders()), json.loads(raw)
        connection.close()
        return result

    def static_page(self):
        connection = http.client.HTTPConnection(
            "127.0.0.1", self.server.bind_port, timeout=5
        )
        connection.request("GET", "/index.html", headers={"Host": self.host})
        response = connection.getresponse()
        result = response.status, response.read().decode("utf-8")
        connection.close()
        return result

    def cli(self, *arguments, stdin=""):
        stdout = io.StringIO()
        stderr = io.StringIO()
        code = cli_main(
            [
                "--data-root",
                str(ROOT / "data"),
                "--state-root",
                str(self.state_root),
                *arguments,
            ],
            stdin=io.StringIO(stdin),
            stdout=stdout,
            stderr=stderr,
        )
        rendered = stdout.getvalue() or stderr.getvalue()
        self.assertTrue(rendered)
        self.assertEqual(rendered.count("\n"), 1)
        return code, json.loads(rendered)

    def browser_model(self, detail, lesson):
        source = APP_JS.read_text(encoding="utf-8")
        boot = source.rfind("  bindNavigation();")
        self.assertGreater(boot, 0)
        instrumented = source[:boot] + """
  globalThis.__firstCardAcceptance = {
    dimensions: inspectableDimensionRows,
    serving: lessonServingModel
  };
}());
const detail = %s;
const lesson = %s;
process.stdout.write(JSON.stringify({
  dimensions: __firstCardAcceptance.dimensions({inspectableDimensions: detail.inspectable_dimensions}),
  serving: __firstCardAcceptance.serving(lesson)
}));
""" % (json.dumps(detail), json.dumps(lesson))
        completed = subprocess.run(
            ["node"],
            input=instrumented,
            text=True,
            capture_output=True,
            cwd=ROOT,
            timeout=20,
            check=False,
        )
        self.assertEqual(completed.returncode, 0, completed.stderr)
        return json.loads(completed.stdout)

    @staticmethod
    def observation(stage_id):
        result = {"outcome": "observed"}
        if stage_id == "scene_elicitation":
            result.update(
                {
                    "response_language": "und",
                    "dimensions": {
                        "recognition": {
                            "value": 0.5,
                            "evidence_strength": 0.5,
                            "source": "learner_action",
                        },
                        "interpretation": {
                            "value": 0.5,
                            "evidence_strength": 0.5,
                            "source": "learner_action",
                        },
                        "confidence": {
                            "value": 0.4,
                            "evidence_strength": 0.25,
                            "source": "self_report",
                        },
                    },
                }
            )
        elif stage_id == "production":
            result.update(
                {
                    "response_language": "ja",
                    "dimensions": {
                        "production": {
                            "value": 0.7,
                            "evidence_strength": 0.7,
                            "source": "learner_action",
                        }
                    },
                }
            )
        elif stage_id == "teach_back":
            result.update(
                {
                    "response_language": "ja",
                    "dimensions": {
                        "interpretation": {
                            "value": 0.75,
                            "evidence_strength": 0.7,
                            "source": "learner_action",
                        }
                    },
                }
            )
        elif stage_id == "contribution_invitation":
            result["contribution_intent"] = "considering"
        return result

    def test_first_card_matrix_and_private_loop_have_service_api_cli_browser_parity(self):
        detail = self.service.card("C01")
        api_detail = self.request("GET", "/v1/cards/C01")
        self.assertEqual(api_detail[0], 200)
        code, cli_detail = self.cli("card", "C01")
        self.assertEqual(code, 0)
        self.assertEqual(canonical_json(detail), canonical_json(api_detail[2]))
        self.assertEqual(canonical_json(detail), canonical_json(cli_detail))

        card = detail["card"]
        self.assertEqual(card["languages"], ["ja"])
        self.assertNotIn("en", [label.get("language") for label in card["labels"]])
        dimensions = detail["inspectable_dimensions"]
        self.assertEqual(tuple(dimensions["dimension_order"]), DIMENSION_ORDER)
        rows = {row["key"]: row for row in dimensions["dimensions"]}
        self.assertEqual(rows["concept"]["status"], "available")
        self.assertEqual(rows["residual"]["status"], "available")
        self.assertEqual(rows["sense"]["status"], "not_asserted")
        self.assertEqual(rows["construction"]["status"], "not_asserted")
        self.assertEqual(rows["gesture"]["status"], "not_asserted")
        self.assertEqual(
            rows["pronunciation"]["status"],
            "unavailable_missing_licensed_media",
        )
        self.assertEqual(rows["pronunciation"]["refs"], [])
        self.assertIn("no licensed Japanese audio", rows["pronunciation"]["reason"])
        self.assertEqual(
            set(rows["concept"]["refs"]), set(card["graph_refs"]["focal"])
        )
        self.assertEqual(
            set(rows["residual"]["refs"]), set(card["graph_refs"]["residual"])
        )
        self.assertTrue(
            all(
                row["truth_labels"]["teaching"]
                == "candidate_not_accepted_for_teaching"
                for row in rows.values()
            )
        )

        claims = detail["claims"]["claims"]
        self.assertEqual(len(claims), 2)
        self.assertEqual(len({canonical_json(item["object"]) for item in claims}), 2)
        for claim in claims:
            self.assertTrue(claim["scope"])
            self.assertIsInstance(claim["confidence"]["value"], (int, float))
            self.assertTrue(claim["confidence"]["basis"])
            self.assertTrue(claim["confidence"]["uncertainty"])
            self.assertTrue(claim["validation_facets"])
            self.assertTrue(claim["evidence"])
        for source in detail["sources"]:
            self.assertTrue(source["license"])
            self.assertTrue(source["permitted_use"])
        self.assertTrue(card["extensions"]["hapa.language.provenance"])
        self.assertLess(card["lesson"]["duration_minutes"], 10)
        self.assertIn("elicit_prior_model", card["lesson"]["sequence"])
        self.assertIn("teach_back", card["lesson"]["sequence"])

        started = self.request(
            "POST",
            "/v1/lessons/start",
            {
                "card_id": "C01",
                "learner_id": "learner:first-card",
                "lesson_id": "lesson:first-card-e2e",
            },
            "first-card.lesson.start",
        )
        self.assertEqual(started[0], 200)
        lesson = started[2]["lesson"]
        self.assertIsNone(lesson["pivot_language"])
        self.assertFalse(lesson["english_required"])
        self.assertEqual(lesson["target_languages"], ["ja"])
        self.assertEqual(lesson["duration_minutes"], 6)
        self.assertEqual(tuple(lesson["sequence"]), LESSON_STAGE_IDS)
        self.assertEqual(lesson["lesson_selection"]["adaptation_label"], "baseline")
        self.assertEqual(
            lesson["stages"][1]["purpose_key"],
            "elicit_prior_model_and_mark_transfer_as_hypothesis",
        )
        self.assertNotEqual(
            lesson["sequence"].index("production"),
            lesson["sequence"].index("teach_back"),
        )

        first_command = {
            "lesson_id": lesson["lesson_id"],
            "step": LESSON_STAGE_IDS[0],
            "expected_version": lesson["version"],
            "observation": self.observation(LESSON_STAGE_IDS[0]),
        }
        code, stepped = self.cli(
            "lesson",
            "step",
            "--json",
            json.dumps(first_command),
            "--idempotency-key",
            "first-card.lesson.step.0",
        )
        self.assertEqual(code, 0)
        lesson = stepped["lesson"]
        for index, stage_id in enumerate(LESSON_STAGE_IDS[1:-1], start=1):
            lesson = self.service.lesson_step(
                {
                    "lesson_id": lesson["lesson_id"],
                    "step": stage_id,
                    "expected_version": lesson["version"],
                    "observation": self.observation(stage_id),
                },
                "first-card.lesson.step.%d" % index,
            )["lesson"]
        final_stage = LESSON_STAGE_IDS[-1]
        final = self.request(
            "POST",
            "/v1/lessons/step",
            {
                "lesson_id": lesson["lesson_id"],
                "step": final_stage,
                "expected_version": lesson["version"],
                "observation": self.observation(final_stage),
            },
            "first-card.lesson.step.8",
        )
        self.assertEqual(final[0], 200)
        lesson = final[2]["lesson"]
        code, completed = self.cli(
            "lesson",
            "complete",
            "--lesson-id",
            lesson["lesson_id"],
            "--expected-version",
            str(lesson["version"]),
            "--idempotency-key",
            "first-card.lesson.complete",
        )
        self.assertEqual(code, 0)
        lesson = completed["lesson"]
        self.assertEqual(lesson["status"], "completed")
        self.assertEqual(lesson["completion_quality"], "completed_with_evidence")
        self.assertFalse(lesson["completion_summary"]["mastery_claimed"])
        self.assertEqual(len(lesson["stage_trace"]), 9)

        canary = "HAPA_PRIVATE_CANARY_FIRST_CARD_E2E"
        practice = self.service.practice(
            {
                "card_id": "C01",
                "learner_id": "learner:first-card",
                "lesson_id": lesson["lesson_id"],
                "expected_lesson_version": lesson["version"],
                "stage": "novel_application",
                "mastery": mastery(include_teach_back=True),
                "private_evidence": {"raw_transcript": canary},
            },
            "first-card.practice",
        )["practice"]
        self.assertIn("teach_back", practice["mastery"])
        self.assertIn("production", practice["mastery"])
        self.assertIsNot(
            practice["mastery"]["teach_back"], practice["mastery"]["production"]
        )
        self.assertEqual(practice["privacy_class"], "private_learner")
        self.assertEqual(practice["export_class"], "never")

        before = canonical_json(self.service.card("C01"))
        proposed = self.service.contribution_propose(
            {
                "card_id": "C01",
                "author_id": "author:first-card",
                "proposal": {
                    "kind": "disagreement",
                    "statement": "A scoped fixture-only alternative for review.",
                },
                "scope": {"languages": ["ja"]},
                "source_ids": [item["identity"]["global_id"] for item in detail["sources"]],
                "license": "CC-BY-4.0",
            },
            "first-card.contribution.propose",
        )["contribution"]
        reviewed = self.service.contribution_review(
            {
                "contribution_id": proposed["contribution_id"],
                "reviewer_id": "reviewer:first-card",
                "decision": "accept",
                "note": "Accept as a candidate proposal only.",
                "expected_version": 1,
            },
            "first-card.contribution.review",
        )["contribution"]
        self.assertEqual(reviewed["status"], "reviewed_candidate")
        self.assertFalse(reviewed["accepted_for_teaching"])
        self.assertEqual(before, canonical_json(self.service.card("C01")))

        restarted = HapaLanguageService(
            data_root=ROOT / "data",
            state_root=self.state_root,
            identity_signer=DeterministicSigner(),
            sync_runtime=None,
        )
        self.assertEqual(canonical_json(restarted.card("C01")), before)
        self.assertEqual(restarted.lesson(lesson["lesson_id"])["lesson"], lesson)
        self.assertEqual(restarted.status()["replication"]["status"], "unavailable")
        self.assertEqual(self.service.storage.events("public"), [])
        exported = canonical_json(self.service.export_jsonld())
        self.assertNotIn(canary, exported)
        self.assertNotIn("learner:first-card", exported)

        browser = self.browser_model(detail, lesson)
        self.assertEqual(
            tuple(row["key"] for row in browser["dimensions"]), DIMENSION_ORDER
        )
        self.assertEqual(
            {row["key"]: row["status"] for row in browser["dimensions"]},
            {key: rows[key]["status"] for key in DIMENSION_ORDER},
        )
        self.assertEqual(browser["serving"]["version"], "1.0.0")
        self.assertEqual(browser["serving"]["adaptationLabel"], "baseline")
        static_status, static_html = self.static_page()
        self.assertEqual(static_status, 200)
        for fragment in (
            "English is never required",
            "lesson-context-version",
            "lesson-context-adaptation",
            "Independent Card dimensions",
        ):
            self.assertIn(fragment, static_html + APP_JS.read_text(encoding="utf-8"))

    def _consent_and_practice_cohort(self):
        for index in range(5):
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
                "first-card.aggregate.consent.%d" % index,
            )
            self.service.practice(
                {
                    "card_id": "C01",
                    "learner_id": learner_id,
                    "stage": "novel_application",
                    "mastery": mastery(0.6 + index / 100.0),
                    "private_evidence": {
                        "raw_transcript": "HAPA_PRIVATE_CANARY_COHORT_%d" % index
                    },
                },
                "first-card.aggregate.practice.%d" % index,
            )

    def test_consented_aggregate_revision_is_selected_and_served_only_to_later_learners(self):
        self._consent_and_practice_cohort()
        aggregate = self.service.learning_aggregate_derive(
            {
                "card_id": "C01",
                "lesson_version": "1.0.0",
                "expected_version": 0,
                "authority": authority(
                    "researcher:first-card",
                    "researcher",
                    "aggregate_research.derive",
                ),
            },
            "first-card.aggregate.derive",
        )["aggregate"]
        self.assertEqual(aggregate["evidence"]["cohort_size"], 5)
        proposed = self.service.lesson_revision_propose(
            {
                "card_id": "C01",
                "lesson_version": "1.0.0",
                "candidate_version": "1.1.0-first-card",
                "expected_aggregate_version": 1,
                "teaching_change": {
                    "teaching_strategy_code": "contrastive.retrieval",
                    "target_stage_ids": ["production"],
                    "expected_effect_code": "improve.production",
                },
                "authority": authority(
                    "author:first-card", "teaching_author", "lesson_revision.propose"
                ),
            },
            "first-card.revision.propose",
        )["revision"]
        reviewed = self.service.lesson_revision_review(
            {
                "proposal_id": proposed["proposal_id"],
                "decision": "accept",
                "note": "Independent bounded-strategy review; not an efficacy claim.",
                "expected_version": 1,
                "authority": authority(
                    "reviewer:first-card",
                    "teaching_reviewer",
                    "lesson_revision.review",
                ),
            },
            "first-card.revision.review",
        )["revision"]
        self.assertTrue(reviewed["accepted_for_later_learners"])

        selection_command = {
            "card_id": "C01",
            "lesson_version": "1.0.0",
            "learner_id": "learner:later",
            "authority": authority(
                "learner:later", "learner", "lesson_revision.select"
            ),
        }
        service_selection = self.service.learning_lesson_select(selection_command)
        api_selection = self.request(
            "POST", "/v1/learning-intelligence/lesson-selection", selection_command
        )
        code, cli_selection = self.cli(
            "learning-intelligence", "select", "--json", json.dumps(selection_command)
        )
        self.assertEqual(api_selection[0], 200)
        self.assertEqual(code, 0)
        self.assertEqual(canonical_json(service_selection), canonical_json(api_selection[2]))
        self.assertEqual(canonical_json(service_selection), canonical_json(cli_selection))
        self.assertEqual(
            service_selection["selection"]["version"], "1.1.0-first-card"
        )

        start_command = {
            "card_id": "C01",
            "learner_id": "learner:later",
            "lesson_id": "lesson:first-card-later",
        }
        first = self.request(
            "POST",
            "/v1/lessons/start",
            start_command,
            "first-card.later.start",
        )
        replay = self.request(
            "POST",
            "/v1/lessons/start",
            start_command,
            "first-card.later.start",
        )
        self.assertEqual(first[0], 200)
        self.assertEqual(replay[0], 200)
        self.assertTrue(replay[2]["receipt"]["idempotent"])
        self.assertEqual(replay[2]["lesson"], first[2]["lesson"])
        later = first[2]["lesson"]
        self.assertEqual(later["lesson_version"], "1.1.0-first-card")
        self.assertEqual(later["baseline_lesson_version"], "1.0.0")
        self.assertEqual(
            later["lesson_selection"]["adaptation_label"],
            "adapted_from_aggregate_evidence",
        )
        self.assertFalse(later["lesson_selection"]["truth_labels"]["proven_better"])
        self.assertEqual(
            [stage["stage_id"] for stage in later["stages"] if "adaptation" in stage],
            ["production"],
        )
        production = next(
            stage for stage in later["stages"] if stage["stage_id"] == "production"
        )
        self.assertEqual(
            production["adaptation"]["teaching_strategy_code"],
            "contrastive.retrieval",
        )
        code, shown = self.cli(
            "lesson", "show", "--lesson-id", later["lesson_id"]
        )
        self.assertEqual(code, 0)
        self.assertEqual(shown["lesson"], later)

        source_command = {
            "card_id": "C01",
            "learner_id": "learner:aggregate:0",
            "lesson_id": "lesson:first-card-source",
        }
        code, source_started = self.cli(
            "lesson",
            "start",
            "--json",
            json.dumps(source_command),
            "--idempotency-key",
            "first-card.source.start",
        )
        self.assertEqual(code, 0)
        source_lesson = source_started["lesson"]
        self.assertEqual(source_lesson["lesson_version"], "1.0.0")
        self.assertEqual(source_lesson["lesson_selection"]["adaptation_label"], "baseline")
        self.assertFalse(any("adaptation" in stage for stage in source_lesson["stages"]))
        api_source = self.request(
            "GET", "/v1/lessons/" + source_lesson["lesson_id"]
        )
        self.assertEqual(api_source[0], 200)
        self.assertEqual(api_source[2]["lesson"], source_lesson)

        restarted = HapaLanguageService(
            data_root=ROOT / "data",
            state_root=self.state_root,
            identity_signer=DeterministicSigner(),
            sync_runtime=None,
        )
        after_restart = restarted.lesson_start(
            {
                "card_id": "C01",
                "learner_id": "learner:later:restart",
                "lesson_id": "lesson:first-card-restart",
            },
            "first-card.restart.start",
        )["lesson"]
        self.assertEqual(after_restart["lesson_version"], "1.1.0-first-card")
        self.assertEqual(
            [
                stage["stage_id"]
                for stage in after_restart["stages"]
                if "adaptation" in stage
            ],
            ["production"],
        )
        browser = self.browser_model(self.service.card("C01"), later)
        self.assertEqual(browser["serving"]["version"], "1.1.0-first-card")
        self.assertEqual(
            browser["serving"]["adaptationLabel"],
            "adapted_from_aggregate_evidence",
        )
        self.assertEqual(
            browser["serving"]["stageAdaptations"][0]["stageId"], "production"
        )
        self.assertEqual(
            browser["serving"]["stageAdaptations"][0]["strategy"],
            "contrastive.retrieval",
        )
        self.assertFalse(browser["serving"]["provenBetter"])
        self.assertTrue(browser["serving"]["truthLabelsComplete"])

        public = canonical_json(self.service.storage.events("public"))
        self.assertNotIn("learner:aggregate", public)
        self.assertNotIn("HAPA_PRIVATE_CANARY", public)
        self.assertFalse(
            any(
                scan_public_payload(event["payload"])
                for event in self.service.storage.events("public")
            )
        )

    def test_two_scoped_lineage_forks_keep_c01_claim_evidence_in_conflict(self):
        detail = self.service.card("C01")
        claim_ids = {
            claim["identity"]["global_id"] for claim in detail["claims"]["claims"]
        }
        workbench = self.service.lineage_conflicts()
        claim_refs = sorted(
            [
                ref
                for ref in workbench["available_artifact_refs"]
                if ref["artifact_kind"] == "claim"
                and ref["artifact_id"] in claim_ids
            ],
            key=canonical_json,
        )
        self.assertEqual({ref["artifact_id"] for ref in claim_refs}, claim_ids)
        root_ref = claim_refs[0]
        card = detail["card"]

        def command(branch, projection_digest):
            return {
                "schema_version": LINEAGE_ACTION_COMMAND_SCHEMA,
                "action": "fork",
                "actor_id": "actor:first-card-lineage",
                "card_id": card["identity"]["global_id"],
                "card_version": card["identity"]["version"],
                "inputs": [copy.deepcopy(root_ref)],
                "result": {
                    "artifact_kind": "claim",
                    "artifact_id": "urn:hapa:language:first-card-analysis:" + branch,
                    "version": "1.0.0",
                    "digest": hashlib.sha256(
                        (branch + canonical_json(claim_refs)).encode("utf-8")
                    ).hexdigest(),
                },
                "scope": None,
                "evidence_refs": copy.deepcopy(claim_refs),
                "governance_ref": None,
                "presentation": None,
                "expected_projection_digest": projection_digest,
            }

        first = self.service.lineage_action_create(
            command("one", workbench["projection_digest"]),
            "first-card.lineage.fork.one",
        )
        second = self.service.lineage_action_create(
            command("two", first["projection_digest"]),
            "first-card.lineage.fork.two",
        )
        self.assertGreaterEqual(second["conflict_count"], 1)
        conflicted = self.service.lineage_conflicts()
        branch_ids = {
            "urn:hapa:language:first-card-analysis:one",
            "urn:hapa:language:first-card-analysis:two",
        }
        conflict = next(
            item
            for item in conflicted["conflicts"]
            if branch_ids.issubset(
                {ref["artifact_id"] for ref in item["active_heads"]}
            )
        )
        self.assertFalse(conflict["settled"])
        for record in self.service.lineage_actions()["actions"]:
            if record["action"]["action"] != "fork":
                continue
            self.assertEqual(
                {ref["artifact_id"] for ref in record["action"]["evidence_refs"]},
                claim_ids,
            )
        self.assertEqual(
            {
                claim["identity"]["global_id"]
                for claim in self.service.card("C01")["claims"]["claims"]
            },
            claim_ids,
        )
        self.assertTrue(
            all(
                claim["competes_with"] == []
                for claim in self.service.card("C01")["claims"]["claims"]
            )
        )

    def test_signed_c01_history_reconstructs_on_a_second_real_hypercore_peer(self):
        node = shutil.which("node")
        self.assertIsNotNone(node, "Node is required by the Hypercore release gate")
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            origin_root = root / "origin"
            peer_root = root / "peer"
            origin_root.mkdir()
            peer_root.mkdir()
            signer = IdentitySidecar(origin_root, node_binary=node)
            origin = HypercoreSidecar(origin_root, node_binary=node)
            peer = HypercoreSidecar(peer_root, node_binary=node)
            feed_id = "bundle:c01:first-card-e2e"
            feed = origin.init_feed(feed_id, feed_type="bundle")
            bundle = build_card_bundle(
                card=json.loads((ROOT / "data/cards/c01.json").read_text()),
                graph=json.loads((ROOT / "data/graph/c01.json").read_text()),
                claim_set=json.loads((ROOT / "data/claims/c01.json").read_text()),
                source_registry=json.loads(
                    (ROOT / "data/source-registry.json").read_text()
                ),
                signer=signer,
                feed_id=feed_id,
                actor_id="curator:first-card-e2e",
                generated_at="2026-07-15T00:00:00.000Z",
            )
            appended = origin.append(feed_id, bundle)
            server = subprocess.Popen(
                [
                    node,
                    str(HYPERCORE_SCRIPT),
                    "--state-root",
                    str(origin_root),
                    "serve",
                    "--port",
                    "0",
                ],
                text=True,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
            )
            try:
                ready, _, _ = select.select([server.stdout], [], [], 15)
                self.assertTrue(ready, "Hypercore origin did not announce readiness")
                announcement = json.loads(server.stdout.readline())
                self.assertTrue(announcement["ok"], announcement)
                synced = peer.sync_select(
                    host="127.0.0.1",
                    port=announcement["port"],
                    selections=[
                        {
                            "feed_key": feed["feed_key"],
                            "blocks": [
                                {
                                    "index": appended["receipt"]["block_index"],
                                    "event_id": bundle["event_id"],
                                    "digest": bundle["digest"],
                                }
                            ],
                        }
                    ],
                )
                self.assertEqual(synced["status"], "complete")
                verified = peer.verify(feed_key=feed["feed_key"])
                self.assertEqual(verified["status"], "verified")
                inspected = peer.inspect(feed_key=feed["feed_key"])
                replicated_events = [
                    block["value"]
                    for block in inspected["blocks"]
                    if block["index"] > 0
                ]
                self.assertEqual(len(replicated_events), 1)
                self.assertEqual(canonical_json(replicated_events[0]), canonical_json(bundle))
                key_id = signer.identity()["key_id"]
                reconstructed = reconstruct_selected_bundles(
                    replicated_events,
                    trust={key_id: "trusted"},
                    verifier={key_id: signer},
                )
                self.assertIn(reconstructed["status"], {"ready", "partial"})
                self.assertEqual(reconstructed["accepted_event_ids"], [bundle["event_id"]])
                self.assertEqual(reconstructed["quarantine"], [])
                self.assertEqual(
                    reconstructed["projection"]["cards"][0]["identity"]["global_id"],
                    self.service.card("C01")["card"]["identity"]["global_id"],
                )
                self.assertEqual(len(reconstructed["projection"]["claims"]), 2)
                self.assertEqual(
                    hashlib.sha256(canonical_json(replicated_events).encode("utf-8")).hexdigest(),
                    hashlib.sha256(canonical_json([bundle]).encode("utf-8")).hexdigest(),
                )
            finally:
                if server.poll() is None:
                    server.terminate()
                    try:
                        server.wait(timeout=10)
                    except subprocess.TimeoutExpired:
                        server.kill()
                        server.wait(timeout=5)
                if server.stdout is not None:
                    server.stdout.close()
                if server.stderr is not None:
                    server.stderr.close()


if __name__ == "__main__":
    unittest.main()
