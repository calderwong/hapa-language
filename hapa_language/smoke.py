"""Canonical isolated Hapa Language smoke flow."""

from __future__ import annotations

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
        exported = check("jsonld_export", lambda: service.export_jsonld(["C01"]))
        bundle = exported.get("bundle")
        if bundle:
            check(
                "jsonld_import_dry_run",
                lambda: service.verify_jsonld_import({"bundle": bundle, "dry_run": True}),
            )
        check("event_chains", service.verify_events)
        check("progress", lambda: service.progress("learner:smoke"))

    ok = bool(checks) and all(item["ok"] for item in checks.values())
    return {
        "ok": ok,
        "status": "passed" if ok else "failed",
        "schema_version": "hapa.language.smoke.v1",
        "isolated_state": True,
        "checks": checks,
    }
