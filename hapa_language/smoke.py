"""Canonical isolated Hapa Language smoke flow."""

from __future__ import annotations

import hashlib
import json
import tempfile
import time
from pathlib import Path
from typing import Any, Callable, Dict, Mapping, Optional


def run_smoke(*, data_root: Optional[Path] = None) -> Dict[str, Any]:
    """Exercise reads, mutations, replay, interchange, and custody in isolation.

    Smoke never consumes or changes the operator's ordinary learner history.  A
    temporary state root makes repeated invocations deterministic in behavior
    while receipts remain fresh implementation evidence.
    """

    from .constants import project_root
    from .events import canonical_json
    from .service import HapaLanguageService
    from .storage import scan_public_payload

    suite_started = time.monotonic()
    checks: Dict[str, Dict[str, Any]] = {}
    check_durations: Dict[str, float] = {}

    def record_check(
        name: str,
        *,
        ok: bool,
        status: str,
        duration_seconds: float,
        error: Optional[str] = None,
    ) -> None:
        result: Dict[str, Any] = {"ok": bool(ok), "status": str(status)}
        if error is not None:
            result["error"] = error
        checks[name] = result
        check_durations[name] = check_durations.get(name, 0.0) + max(
            float(duration_seconds), 0.0
        )

    def check(name: str, operation: Callable[[], Mapping[str, Any]]) -> Mapping[str, Any]:
        started = time.monotonic()
        try:
            result = operation()
            record_check(
                name,
                ok=result.get("ok") is True,
                status=result.get(
                    "status", "passed" if result.get("ok") else "failed"
                ),
                duration_seconds=time.monotonic() - started,
            )
            return result
        except Exception as exc:
            record_check(
                name,
                ok=False,
                status="failed",
                error=exc.__class__.__name__,
                duration_seconds=time.monotonic() - started,
            )
            return {"ok": False}

    committed_data_root = (project_root() / "data").resolve()
    selected_data_root = (data_root or committed_data_root).resolve()
    data_custody = (
        "committed_repository_data"
        if selected_data_root == committed_data_root
        else "caller_supplied_data"
    )

    with tempfile.TemporaryDirectory(prefix="hapa-language-smoke-") as state:
        service = HapaLanguageService(
            data_root=selected_data_root,
            state_root=state,
        )
        check("health", service.health)
        check("readiness", service.readiness)
        cards = check("cards", service.cards)
        if cards.get("count") != 10:
            record_check(
                "cards",
                ok=False,
                status="unexpected_card_count",
                duration_seconds=0.0,
            )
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
        recommendation_before = {
            "private_count": len(service.storage.events("private")),
            "public_count": len(service.storage.events("public")),
            "private_digest": service.storage.projection_digest("private"),
            "public_digest": service.storage.projection_digest("public"),
        }
        policy_result = check(
            "recommendation_policy", service.recommendation_policy
        )
        if policy_result.get("policy", {}).get("factor_count") != 12:
            record_check(
                "recommendation_policy",
                ok=False,
                status="factor_contract_mismatch",
                duration_seconds=0.0,
            )
        recommendation_result = check(
            "recommendation_preview",
            lambda: service.recommendation_preview(
                {
                    "schema_version": "hapa.language.recommendation-request.v1",
                    "learner_id": "learner:smoke",
                    "as_of": "2026-07-15T12:00:00Z",
                    "limit": 3,
                    "weights": {},
                    "dry_run": True,
                }
            ),
        )
        recommendation_after = {
            "private_count": len(service.storage.events("private")),
            "public_count": len(service.storage.events("public")),
            "private_digest": service.storage.projection_digest("private"),
            "public_digest": service.storage.projection_digest("public"),
        }
        if (
            recommendation_before != recommendation_after
            or recommendation_result.get("status") != "computed_not_stored"
            or len(recommendation_result.get("recommendations", [])) != 3
        ):
            record_check(
                "recommendation_preview",
                ok=False,
                status="preview_persistence_or_shape_mismatch",
                duration_seconds=0.0,
            )

        def authority(actor_id: str, role: str, scope: str) -> Dict[str, Any]:
            return {
                "actor_id": actor_id,
                "role": role,
                "scopes": [scope],
                "status": "declared_not_verified",
            }

        aggregate_mastery = {
            name: {
                "value": 0.7,
                "evidence_strength": 0.8,
                "evidence_source": "learner_action",
                "uncertainty": 0.2,
                "source_stage": "novel_application",
                "observed": True,
                "mastery_claimed": False,
            }
            for name in (
                "recognition", "production", "conceptual_interpretation", "confidence"
            )
        }
        for index in range(5):
            learner_id = "learner:smoke:aggregate:%d" % index
            check(
                "aggregate_consent_%d" % (index + 1),
                lambda index=index, learner_id=learner_id: service.learning_consent(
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
                    "smoke.aggregate.consent.%d.v1" % index,
                ),
            )
            check(
                "aggregate_practice_%d" % (index + 1),
                lambda index=index, learner_id=learner_id: service.practice(
                    {
                        "card_id": "C01",
                        "learner_id": learner_id,
                        "stage": "novel_application",
                        "mastery": aggregate_mastery,
                        "private_evidence": {
                            "raw_transcript": "HAPA_PRIVATE_CANARY_SMOKE_AGGREGATE_%d" % index
                        },
                    },
                    "smoke.aggregate.practice.%d.v1" % index,
                ),
            )
        aggregate = check(
            "learning_aggregate_derive",
            lambda: service.learning_aggregate_derive(
                {
                    "card_id": "C01",
                    "lesson_version": "1.0.0",
                    "expected_version": 0,
                    "authority": authority(
                        "researcher:smoke", "researcher", "aggregate_research.derive"
                    ),
                },
                "smoke.aggregate.derive.v1",
            ),
        )
        aggregate_state = aggregate.get("aggregate", {})
        if aggregate_state:
            boundary_started = time.monotonic()
            public_rendered = json.dumps(service.storage.events("public"), ensure_ascii=False)
            boundary_ok = (
                aggregate_state.get("evidence", {}).get("cohort_size") == 5
                and "learner:smoke:aggregate" not in public_rendered
                and "HAPA_PRIVATE_CANARY" not in public_rendered
                and not any(
                    scan_public_payload(event.get("payload"))
                    for event in service.storage.events("public")
                )
            )
            record_check(
                "learning_aggregate_boundary",
                ok=boundary_ok,
                status="passed" if boundary_ok else "failed",
                duration_seconds=time.monotonic() - boundary_started,
            )
            revision = check(
                "lesson_revision_propose",
                lambda: service.lesson_revision_propose(
                    {
                        "card_id": "C01",
                        "lesson_version": "1.0.0",
                        "candidate_version": "1.1.0-smoke",
                        "expected_aggregate_version": 1,
                        "teaching_change": {
                            "teaching_strategy_code": "contrastive.retrieval",
                            "target_stage_ids": ["production"],
                            "expected_effect_code": "improve.production",
                        },
                        "authority": authority(
                            "author:smoke", "teaching_author", "lesson_revision.propose"
                        ),
                    },
                    "smoke.lesson.revision.propose.v1",
                ),
            ).get("revision", {})
            if revision:
                check(
                    "lesson_revision_review",
                    lambda: service.lesson_revision_review(
                        {
                            "proposal_id": revision["proposal_id"],
                            "decision": "accept",
                            "note": "Independent smoke review of bounded teaching change.",
                            "expected_version": 1,
                            "authority": authority(
                                "reviewer:smoke",
                                "teaching_reviewer",
                                "lesson_revision.review",
                            ),
                        },
                        "smoke.lesson.revision.review.v1",
                    ),
                )
                selected = check(
                    "lesson_revision_select_later",
                    lambda: service.learning_lesson_select(
                        {
                            "card_id": "C01",
                            "lesson_version": "1.0.0",
                            "learner_id": "learner:smoke:later",
                            "authority": authority(
                                "learner:smoke:later", "learner", "lesson_revision.select"
                            ),
                        }
                    ),
                )
                if selected.get("selection", {}).get("version") != "1.1.0-smoke":
                    record_check(
                        "lesson_revision_select_later",
                        ok=False,
                        status="candidate_not_selected",
                        duration_seconds=0.0,
                    )
            withdrawn = check(
                "learning_aggregate_withdraw",
                lambda: service.learning_aggregate_withdraw(
                    {
                        "card_id": "C01",
                        "lesson_version": "1.0.0",
                        "learner_id": "learner:smoke:aggregate:0",
                        "withdrawal_state": "withdrawn",
                        "reason_code": "smoke.privacy_withdrawal",
                        "expected_version": 1,
                        "authority": authority(
                            "learner:smoke:aggregate:0",
                            "learner",
                            "aggregate_research.withdraw",
                        ),
                    },
                    "smoke.aggregate.withdraw.v1",
                ),
            )
            if withdrawn.get("aggregate", {}).get("status") != "invalidated":
                record_check(
                    "learning_aggregate_withdraw",
                    ok=False,
                    status="expected_cohort_invalidation",
                    duration_seconds=0.0,
                )
            check(
                "learning_projection_rebuild",
                lambda: {
                    "ok": (
                        service.storage.rebuild_projections("private").event_count > 0
                        and service.storage.rebuild_projections("public").event_count == 2
                    ),
                    "status": "rebuilt",
                },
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
                record_check(
                    "trajectory_hypothesis_replay",
                    ok=False,
                    status="receipt_replay_mismatch",
                    duration_seconds=0.0,
                )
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
                custody_started = time.monotonic()
                private_ok = (
                    "HAPA_SMOKE_PRIVATE_TRAJECTORY_CANARY"
                    not in json.dumps(projected, ensure_ascii=False)
                    and "HAPA_SMOKE_PRIVATE_TRAJECTORY_CANARY"
                    not in json.dumps(
                        service.storage.events("public"), ensure_ascii=False
                    )
                    and len(heads) == 1
                    and heads[0].get("head_hypothesis_id")
                    == revised.get("hypothesis", {}).get("hypothesis_id")
                    and heads[0].get("expected_version") == 2
                )
                record_check(
                    "trajectory_private_custody",
                    ok=private_ok,
                    status="passed" if private_ok else "failed",
                    duration_seconds=time.monotonic() - custody_started,
                )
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
                    record_check(
                        "trajectory_projection_after_rebuild",
                        ok=False,
                        status="projection_rebuild_mismatch",
                        duration_seconds=0.0,
                    )

        governance_claims = service._claims["C01"]["claims"]
        governance_scope = governance_claims[0]["scope"]

        def governance_actor(
            actor_id: str,
            role: str,
            decision_scope: Optional[Mapping[str, Any]] = None,
        ) -> Dict[str, Any]:
            return {
                "actor_id": actor_id,
                "declared_roles": [role],
                "declared_authority": {
                    "status": "declared_not_verified",
                    "review_domain": "linguistic_cultural",
                    "scope": decision_scope or governance_scope,
                },
                "conflict_disclosures": [],
            }

        governance_cases = []
        for index, claim in enumerate(governance_claims):
            opened = check(
                "governance_case_open_%d" % (index + 1),
                lambda index=index, claim=claim: service.governance_review_case_open(
                    {
                        "target_kind": "claim",
                        "target_id": claim["identity"]["global_id"],
                        "target_version": claim["identity"]["version"],
                        "opened_by": "actor:smoke:governance-steward",
                    },
                    "smoke.governance.open.%d.v1" % (index + 1),
                ),
            )
            if opened.get("review_case"):
                governance_cases.append(opened)
        if len(governance_cases) == 2:
            attestation_command = {
                "review_case_id": governance_cases[0]["review_case"]["review_case_id"],
                "expected_version": 1,
                "action": {
                    "action": "attest",
                    "actor": governance_actor(
                        "actor:smoke:domain-expert", "domain_expert"
                    ),
                    "scope": governance_scope,
                    "facet": "expert_reviewed",
                    "reason": "Scoped smoke evidence review.",
                    "evidence_ids": [governance_claims[0]["evidence"][0]],
                    "needed_evidence": [],
                    "dissent": {"statement": None, "competing_claim_ids": []},
                    "resolves_action_ids": [],
                    "previous_action_id": None,
                    "extensions": {},
                },
            }
            check(
                "governance_attest",
                lambda: service.governance_review_action_append(
                    attestation_command, "smoke.governance.attest.v1"
                ),
            )
            replayed = check(
                "governance_attest_replay",
                lambda: service.governance_review_action_append(
                    attestation_command, "smoke.governance.attest.v1"
                ),
            )
            if replayed.get("receipt", {}).get("idempotent") is not True:
                record_check(
                    "governance_attest_replay",
                    ok=False,
                    status="receipt_replay_mismatch",
                    duration_seconds=0.0,
                )
            challenge = check(
                "governance_challenge",
                lambda: service.governance_review_action_append(
                    {
                        "review_case_id": governance_cases[1]["review_case"]["review_case_id"],
                        "expected_version": 1,
                        "action": {
                            "action": "challenge",
                            "actor": governance_actor(
                                "actor:smoke:community-reviewer",
                                "community_reviewer",
                                governance_claims[1]["scope"],
                            ),
                            "scope": governance_claims[1]["scope"],
                            "facet": "disputed",
                            "reason": "Competing scoped account remains visible.",
                            "evidence_ids": [governance_claims[1]["evidence"][0]],
                            "needed_evidence": [
                                "Contemporary interaction corpus and situated reviewers"
                            ],
                            "dissent": {
                                "statement": "The competing account remains unresolved.",
                                "competing_claim_ids": [
                                    governance_claims[0]["identity"]["global_id"]
                                ],
                            },
                            "resolves_action_ids": [],
                            "previous_action_id": None,
                            "extensions": {},
                        },
                    },
                    "smoke.governance.challenge.v1",
                ),
            )
            curated = check(
                "governance_curated_view",
                lambda: service.governance_curated_view(
                    {
                        "card_id": "C01",
                        "scope": governance_scope,
                        "curator": governance_actor(
                            "actor:smoke:curator", "teaching_curator"
                        ),
                    }
                ),
            )
            view = curated.get("curated_view", {})
            plural_started = time.monotonic()
            plural_ok = (
                challenge.get("projection", {}).get("status")
                == "disputed_candidate"
                and len(view.get("dissent_claim_ids", [])) == 2
                and not any(
                    entry.get("teaching_accepted")
                    for entry in view.get("claim_entries", [])
                )
                and view.get("view_authority")
                == "local_curated_projection_not_consensus"
            )
            record_check(
                "governance_plural_truth",
                ok=plural_ok,
                status="passed" if plural_ok else "failed",
                duration_seconds=time.monotonic() - plural_started,
            )
            before_rebuild = service.governance_review_cases()
            check(
                "governance_projection_rebuild",
                lambda: {
                    "ok": service.storage.rebuild_projections("private").event_count
                    > 0,
                    "status": "rebuilt",
                },
            )
            after_rebuild = service.governance_review_cases()
            parity_started = time.monotonic()
            parity_ok = before_rebuild == after_rebuild
            record_check(
                "governance_rebuild_parity",
                ok=parity_ok,
                status="passed" if parity_ok else "failed",
                duration_seconds=time.monotonic() - parity_started,
            )

        lineage_empty = check("lineage_workbench", service.lineage_conflicts)
        lineage_root = next(
            (
                ref
                for ref in lineage_empty.get("available_artifact_refs", [])
                if ref.get("artifact_kind") == "card_manifest"
                and ref.get("artifact_id")
                == service._cards["C01"]["identity"]["global_id"]
            ),
            None,
        )
        if lineage_root is not None:
            def fork_command(suffix: str, digest: str) -> Dict[str, Any]:
                return {
                    "schema_version": "hapa.language.lineage-action-command.v1",
                    "action": "fork",
                    "actor_id": "actor:smoke:lineage",
                    "card_id": lineage_root["artifact_id"],
                    "card_version": lineage_root["version"],
                    "inputs": [lineage_root],
                    "result": {
                        "artifact_kind": lineage_root["artifact_kind"],
                        "artifact_id": "urn:hapa:language:smoke-branch:" + suffix,
                        "version": "1.0.0",
                        "digest": digest * 64,
                    },
                    "expected_projection_digest": service.lineage_conflicts()[
                        "projection_digest"
                    ],
                }

            lineage_first = check(
                "lineage_fork_one",
                lambda: service.lineage_action_create(
                    fork_command("one", "8"), "smoke.lineage.fork.one.v1"
                ),
            )
            lineage_second = check(
                "lineage_fork_two",
                lambda: service.lineage_action_create(
                    fork_command("two", "9"), "smoke.lineage.fork.two.v1"
                ),
            )
            first_ref = lineage_first.get("record", {}).get("action", {}).get("result")
            second_ref = lineage_second.get("record", {}).get("action", {}).get("result")
            if isinstance(first_ref, Mapping) and isinstance(second_ref, Mapping):
                check(
                    "lineage_compatible_merge",
                    lambda: service.lineage_action_create(
                        {
                            "schema_version": "hapa.language.lineage-action-command.v1",
                            "action": "compatible_merge",
                            "actor_id": "actor:smoke:lineage",
                            "card_id": lineage_root["artifact_id"],
                            "card_version": lineage_root["version"],
                            "inputs": [first_ref, second_ref],
                            "result": None,
                            "presentation": {"density": "comfortable"},
                            "expected_projection_digest": service.lineage_conflicts()[
                                "projection_digest"
                            ],
                        },
                        "smoke.lineage.merge.v1",
                    ),
                )
                check(
                    "lineage_retract",
                    lambda: service.lineage_action_create(
                        {
                            "schema_version": "hapa.language.lineage-action-command.v1",
                            "action": "retract",
                            "actor_id": "actor:smoke:lineage",
                            "card_id": lineage_root["artifact_id"],
                            "card_version": lineage_root["version"],
                            "inputs": [first_ref],
                            "result": None,
                            "expected_projection_digest": service.lineage_conflicts()[
                                "projection_digest"
                            ],
                        },
                        "smoke.lineage.retract.v1",
                    ),
                )
                lineage_projection = check(
                    "lineage_projection", service.lineage_conflicts
                )
                detail = check(
                    "lineage_detail",
                    lambda: service.lineage_conflict(first_ref["artifact_id"]),
                )
                lineage_plural_started = time.monotonic()
                lineage_plural_ok = (
                    lineage_projection.get("conflict_count") == 1
                    and bool(detail.get("presentation_registers"))
                    and any(
                        item.get("lifecycle") == "retracted"
                        for item in detail.get("artifacts", [])
                    )
                )
                record_check(
                    "lineage_plural_truth",
                    ok=lineage_plural_ok,
                    status="passed" if lineage_plural_ok else "failed",
                    duration_seconds=time.monotonic() - lineage_plural_started,
                )
                published = check(
                    "lineage_publish_queue",
                    lambda: service.lineage_publish(
                        {
                            "action_id": lineage_first["record"]["action_id"],
                            "expected_version": 1,
                            "mode": "queue",
                        },
                        "smoke.lineage.publish.v1",
                    ),
                )
                lineage_custody_started = time.monotonic()
                lineage_custody_ok = (
                    published.get("record", {}).get("custody_state")
                    == "local_unacknowledged"
                    and published.get("publication", {}).get("acknowledged")
                    is False
                )
                record_check(
                    "lineage_custody",
                    ok=lineage_custody_ok,
                    status="passed" if lineage_custody_ok else "failed",
                    duration_seconds=time.monotonic() - lineage_custody_started,
                )
            check(
                "lineage_trust",
                lambda: service.lineage_trust_set(
                    {
                        "key_id": "peer:smoke-key",
                        "state": "trusted",
                        "reason_code": "manual_review",
                        "expected_version": 0,
                    },
                    "smoke.lineage.trust.v1",
                ),
            )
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
                    record_check(
                        "peer_sync_append_retry",
                        ok=False,
                        status="receipt_replay_mismatch",
                        duration_seconds=0.0,
                    )
                check(
                    "peer_sync_inspect",
                    lambda: service.sync_inspect({"feed_id": feed_id}),
                )
                check(
                    "peer_sync_verify",
                    lambda: service.sync_verify({"feed_id": feed_id}),
                )

    schema_version = "hapa.language.smoke.v1"
    steps_results = [
        {
            "name": name,
            "ok": item["ok"],
            "duration_seconds": round(check_durations[name], 9),
            "error": (
                None
                if item["ok"]
                else str(item.get("error") or item.get("status") or "failed")
            ),
            "data": {"status": item["status"]},
        }
        for name, item in checks.items()
    ]
    ok = bool(checks) and all(item["ok"] for item in checks.values())
    provenance = {
        "suite": "hapa-language-canonical-smoke",
        "suite_schema": schema_version,
        "state_root": "isolated_temporary",
        "data_root": data_custody,
        "evidence_class": "deterministic_fixture_not_pedagogical_or_community_truth",
    }
    normalized_evidence = {
        "ok": ok,
        "status": "passed" if ok else "failed",
        "schema_version": schema_version,
        "isolated_state": True,
        "steps_results": [
            {
                "name": step["name"],
                "ok": step["ok"],
                "error": step["error"],
                "data": step["data"],
            }
            for step in steps_results
        ],
        "tasks": [],
        "downloads": [],
        "provenance": provenance,
    }
    run_id = "sha256:" + hashlib.sha256(
        canonical_json(normalized_evidence).encode("utf-8")
    ).hexdigest()
    first_failure = next((step for step in steps_results if not step["ok"]), None)
    top_error = (
        None
        if first_failure is None
        else {
            "step": first_failure["name"],
            "code": first_failure["error"],
        }
    )
    return {
        "ok": ok,
        "status": "passed" if ok else "failed",
        "schema_version": schema_version,
        "isolated_state": True,
        "checks": checks,
        "run_id": run_id,
        "steps_results": steps_results,
        "tasks": [],
        "downloads": [],
        "duration_seconds": round(time.monotonic() - suite_started, 9),
        "error": top_error,
        "provenance": provenance,
    }
