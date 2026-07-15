"""Canonical isolated Hapa Language smoke flow."""

from __future__ import annotations

import json
import tempfile
from pathlib import Path
from typing import Any, Callable, Dict, Mapping, Optional


def run_smoke(*, data_root: Optional[Path] = None) -> Dict[str, Any]:
    """Exercise reads, mutations, replay, interchange, and custody in isolation.

    Smoke never consumes or changes the operator's ordinary learner history.  A
    temporary state root makes repeated invocations deterministic in behavior
    while receipts remain fresh implementation evidence.
    """

    from .constants import project_root
    from .service import HapaLanguageService

    checks: Dict[str, Dict[str, Any]] = {}

    def check(name: str, operation: Callable[[], Mapping[str, Any]]) -> Mapping[str, Any]:
        try:
            result = operation()
            checks[name] = {
                "ok": result.get("ok") is True,
                "status": result.get("status", "passed" if result.get("ok") else "failed"),
            }
            return result
        except Exception as exc:
            checks[name] = {
                "ok": False,
                "status": "failed",
                "error": exc.__class__.__name__,
            }
            return {"ok": False}

    with tempfile.TemporaryDirectory(prefix="hapa-language-smoke-") as state:
        service = HapaLanguageService(
            data_root=data_root or project_root() / "data",
            state_root=state,
        )
        check("health", service.health)
        check("readiness", service.readiness)
        cards = check("cards", service.cards)
        if cards.get("count") != 10:
            checks["cards"] = {"ok": False, "status": "unexpected_card_count"}
        check("card_graph_evidence", lambda: service.card("C01"))
        check(
            "profile_onboarding",
            lambda: service.profile_onboard(
                {
                    "learner_id": "learner:smoke",
                    "known_languages": ["English"],
                    "goals": ["conversation"],
                    "privacy_acknowledged": True,
                },
                "smoke.profile.onboard.v1",
            ),
        )
        lesson = check(
            "lesson_start",
            lambda: service.lesson_start(
                {"card_id": "C01", "learner_id": "learner:smoke"},
                "smoke.lesson.start.v1",
            ),
        )
        lesson_id = lesson.get("lesson", {}).get("lesson_id")
        if lesson_id:
            check(
                "lesson_idempotency",
                lambda: service.lesson_start(
                    {"card_id": "C01", "learner_id": "learner:smoke"},
                    "smoke.lesson.start.v1",
                ),
            )
            current = lesson
            for index, stage_id in enumerate(lesson.get("lesson", {}).get("sequence", [])):
                current = check(
                    "lesson_step" if index == 0 else "lesson_step_%d" % (index + 1),
                    lambda index=index, stage_id=stage_id, current=current: service.lesson_step(
                        {
                            "lesson_id": lesson_id,
                            "step": stage_id,
                            "expected_version": current.get("lesson", {}).get("version"),
                        },
                        "smoke.lesson.step.%d.v1" % (index + 1),
                    ),
                )
            check(
                "lesson_complete",
                lambda: service.lesson_complete(
                    {
                        "lesson_id": lesson_id,
                        "expected_version": current.get("lesson", {}).get("version"),
                    },
                    "smoke.lesson.complete.v1",
                ),
            )
        check(
            "private_practice",
            lambda: service.practice(
                {
                    "card_id": "C01",
                    "learner_id": "learner:smoke",
                    "stage": "novel_application",
                    "attempt": {
                        "cue_id": "smoke.practice",
                        "response_mode": "typed",
                        "response_present": True,
                        "intervention": {"kind": "none", "applied": False},
                        "outcome": "successful",
                    },
                    "mastery": {
                        name: {
                            "value": 0.75,
                            "evidence_strength": 0.8,
                            "evidence_source": "learner_action",
                            "uncertainty": 0.2,
                            "source_stage": "novel_application",
                            "observed": True,
                            "mastery_claimed": False,
                        }
                        for name in (
                            "recognition", "production",
                            "conceptual_interpretation", "confidence",
                        )
                    },
                },
                "smoke.practice.v1",
            ),
        )

        def record_trajectory_practice(
            lesson_state: Mapping[str, Any], stage: str, index: int
        ) -> Mapping[str, Any]:
            return service.practice(
                {
                    "card_id": "C05",
                    "learner_id": "learner:smoke",
                    "lesson_id": lesson_state["lesson_id"],
                    "expected_lesson_version": lesson_state["version"],
                    "stage": stage,
                    "attempt": {
                        "cue_id": "smoke.trajectory.%s" % stage,
                        "response_mode": "typed",
                        "response_present": True,
                        "intervention": {"kind": "none", "applied": False},
                        "outcome": (
                            "partial"
                            if stage == "error_or_hesitation"
                            else "successful"
                        ),
                    },
                    "feedback": {
                        "codes": ["feedback.coded"],
                        "form_errors": (
                            ["form.clitic_role"]
                            if stage == "error_or_hesitation"
                            else []
                        ),
                        "concept_errors": (
                            ["concept.agent_frame_import"]
                            if stage == "error_or_hesitation"
                            else []
                        ),
                    },
                    "mastery": {
                        name: {
                            "value": 0.7,
                            "evidence_strength": 0.7,
                            "evidence_source": "learner_action",
                            "uncertainty": 0.3,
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
                    },
                    "private_evidence": {
                        "raw_transcript": "HAPA_SMOKE_PRIVATE_TRAJECTORY_CANARY"
                    },
                },
                "smoke.trajectory.practice.%d.v1" % index,
            )

        trajectory_practices = []
        for index, stage in enumerate(
            ("error_or_hesitation", "delayed_recall"), start=1
        ):
            trajectory_lesson = check(
                "trajectory_lesson_%d" % index,
                lambda index=index: service.lesson_start(
                    {
                        "card_id": "C05",
                        "learner_id": "learner:smoke",
                        "lesson_id": "lesson:smoke:trajectory:%d" % index,
                    },
                    "smoke.trajectory.lesson.%d.v1" % index,
                ),
            )
            lesson_state = trajectory_lesson.get("lesson", {})
            if lesson_state:
                trajectory_practice = check(
                    "trajectory_practice_%d" % index,
                    lambda lesson_state=lesson_state, stage=stage, index=index: record_trajectory_practice(
                        lesson_state, stage, index
                    ),
                )
                if trajectory_practice.get("practice"):
                    trajectory_practices.append(trajectory_practice["practice"])

        if len(trajectory_practices) == 2:
            hypothesis_command = {
                "card_id": "C05",
                "learner_id": "learner:smoke",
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
                "evidence_ids": [trajectory_practices[0]["event_id"]],
                "counterevidence_ids": [],
            }
            proposed = check(
                "trajectory_hypothesis_propose",
                lambda: service.trajectory_hypothesis_propose(
                    hypothesis_command, "smoke.trajectory.hypothesis.propose.v1"
                ),
            )
            replay = check(
                "trajectory_hypothesis_replay",
                lambda: service.trajectory_hypothesis_propose(
                    hypothesis_command, "smoke.trajectory.hypothesis.propose.v1"
                ),
            )
            if replay.get("receipt", {}).get("idempotent") is not True:
                checks["trajectory_hypothesis_replay"] = {
                    "ok": False,
                    "status": "receipt_replay_mismatch",
                }
            hypothesis = proposed.get("hypothesis", {})
            if hypothesis:
                revised = check(
                    "trajectory_hypothesis_revise",
                    lambda: service.trajectory_hypothesis_revise(
                        {
                            "revision_of": hypothesis["hypothesis_id"],
                            "expected_version": 1,
                            "status": "revised",
                            "learner_position": "confirmed",
                            "confidence": 0.7,
                            "counterevidence_ids": [
                                trajectory_practices[1]["event_id"]
                            ],
                        },
                        "smoke.trajectory.hypothesis.revise.v1",
                    ),
                )
                projected = check(
                    "trajectory_projection",
                    lambda: service.trajectory_project(
                        {"card_id": "C05", "learner_id": "learner:smoke"}
                    ),
                )
                heads = projected.get("hypothesis_heads", [])
                private_ok = (
                    "HAPA_SMOKE_PRIVATE_TRAJECTORY_CANARY"
                    not in json.dumps(projected, ensure_ascii=False)
                    and service.storage.events("public") == []
                    and len(heads) == 1
                    and heads[0].get("head_hypothesis_id")
                    == revised.get("hypothesis", {}).get("hypothesis_id")
                    and heads[0].get("expected_version") == 2
                )
                checks["trajectory_private_custody"] = {
                    "ok": private_ok,
                    "status": "passed" if private_ok else "failed",
                }
                check(
                    "trajectory_projection_rebuild",
                    lambda: {
                        "ok": service.storage.rebuild_projections(
                            "private"
                        ).event_count
                        > 0,
                        "status": "rebuilt",
                    },
                )
                rebuilt_projection = check(
                    "trajectory_projection_after_rebuild",
                    lambda: service.trajectory_project(
                        {"card_id": "C05", "learner_id": "learner:smoke"}
                    ),
                )
                if projected != rebuilt_projection:
                    checks["trajectory_projection_after_rebuild"] = {
                        "ok": False,
                        "status": "projection_rebuild_mismatch",
                    }
        exported = check("jsonld_export", lambda: service.export_jsonld(["C01"]))
        bundle = exported.get("bundle")
        if bundle:
            check(
                "jsonld_import_dry_run",
                lambda: service.verify_jsonld_import({"bundle": bundle, "dry_run": True}),
            )
        check("event_chains", service.verify_events)
        check("progress", lambda: service.progress("learner:smoke"))
        sync_doctor = check("peer_sync_doctor", service.sync_doctor)
        check("peer_sync_status", service.sync_status)
        if sync_doctor.get("available") is True:
            from .events import IdentitySidecar
            from .sync import build_card_bundle

            feed_id = "bundle:c01:isolated-smoke"
            identity = IdentitySidecar(service.state_root)
            card_bundle = service.card("C01")
            event = build_card_bundle(
                card=card_bundle["card"],
                graph=card_bundle["graph"],
                claim_set=card_bundle["claims"],
                source_registry=service._source_registry,
                signer=identity,
                feed_id=feed_id,
                actor_id="curator:isolated-smoke",
                generated_at="2026-07-15T00:03:00.000Z",
            )
            initialized = check(
                "peer_sync_init",
                lambda: service.sync_init(
                    {"feed_id": feed_id, "feed_type": "bundle"},
                    "smoke.sync.init.v1",
                ),
            )
            if initialized.get("ok") is True:
                appended = check(
                    "peer_sync_append",
                    lambda: service.sync_append(
                        {"feed_id": feed_id, "event": event},
                        "smoke.sync.append.v1",
                    ),
                )
                retry = check(
                    "peer_sync_append_retry",
                    lambda: service.sync_append(
                        {"feed_id": feed_id, "event": event},
                        "smoke.sync.append.v1",
                    ),
                )
                if (
                    appended.get("receipt") != retry.get("receipt")
                    or retry.get("idempotent") is not True
                ):
                    checks["peer_sync_append_retry"] = {
                        "ok": False,
                        "status": "receipt_replay_mismatch",
                    }
                check(
                    "peer_sync_inspect",
                    lambda: service.sync_inspect({"feed_id": feed_id}),
                )
                check(
                    "peer_sync_verify",
                    lambda: service.sync_verify({"feed_id": feed_id}),
                )

    ok = bool(checks) and all(item["ok"] for item in checks.values())
    return {
        "ok": ok,
        "status": "passed" if ok else "failed",
        "schema_version": "hapa.language.smoke.v1",
        "isolated_state": True,
        "checks": checks,
    }
