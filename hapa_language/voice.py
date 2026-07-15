"""Deterministic, coded pronunciation self-observation helpers.

Browser audio is intentionally outside this module and outside the persisted
practice contract.  A caller may use session-local playback to inform a learner's
self-observation, then submit only the exact mastery row returned here.
"""

from __future__ import annotations

import json
import math
from typing import Any, Dict, Mapping, Optional

from .contracts import fail, reject_unknown_fields, require_fields, require_mapping, require_number


PRONUNCIATION_EVIDENCE_SCHEMA = "hapa.language.pronunciation-evidence.v1"
PRONUNCIATION_SOURCE_STAGE = "attempt"
PRONUNCIATION_SELF_OBSERVATIONS = {
    "not_yet": 0.0,
    "with_support": 0.5,
    "independent": 1.0,
}
PRONUNCIATION_ROW_FIELDS = frozenset(
    {
        "value",
        "evidence_strength",
        "evidence_source",
        "uncertainty",
        "source_stage",
        "observed",
        "mastery_claimed",
    }
)


def _finite_number(value: Any, path: str) -> float:
    number = require_number(value, path)
    if not math.isfinite(number):
        fail("finite", path, "must be finite")
    return number


def validate_pronunciation_evidence(value: Any) -> Dict[str, Any]:
    """Validate an exact pronunciation mastery row derived from self-observation.

    The validator deliberately accepts only ``self_report`` or the canonical
    unobserved row.  A browser recording cannot authenticate a direct observer,
    score speech, or strengthen the evidence source on its own.
    """

    row = require_mapping(value, "$")
    require_fields(row, PRONUNCIATION_ROW_FIELDS, "$")
    reject_unknown_fields(row, PRONUNCIATION_ROW_FIELDS, "$", allow_extensions=False)
    if not isinstance(row["observed"], bool):
        fail("type", "$.observed", "must be boolean")
    if row["mastery_claimed"] is not False:
        fail("mastery_claim", "$.mastery_claimed", "must remain false")
    if row["source_stage"] != PRONUNCIATION_SOURCE_STAGE:
        fail("trajectory_stage", "$.source_stage", "must be the bounded attempt stage")

    uncertainty = _finite_number(row["uncertainty"], "$.uncertainty")
    if row["observed"]:
        observed_value = _finite_number(row["value"], "$.value")
        strength = _finite_number(row["evidence_strength"], "$.evidence_strength")
        if strength <= 0:
            fail("observed_evidence", "$.evidence_strength", "must be greater than zero")
        if row["evidence_source"] != "self_report":
            fail(
                "evidence_source",
                "$.evidence_source",
                "session-local playback supports self-report only",
            )
        return {
            "value": observed_value,
            "evidence_strength": strength,
            "evidence_source": "self_report",
            "uncertainty": uncertainty,
            "source_stage": PRONUNCIATION_SOURCE_STAGE,
            "observed": True,
            "mastery_claimed": False,
        }

    if row["value"] is not None:
        fail("unobserved_evidence", "$.value", "must be null when unobserved")
    if row["evidence_strength"] != 0:
        fail("unobserved_evidence", "$.evidence_strength", "must be zero when unobserved")
    if row["evidence_source"] != "unobserved":
        fail("unobserved_evidence", "$.evidence_source", "must be unobserved")
    if uncertainty != 1.0:
        fail("unobserved_evidence", "$.uncertainty", "must be one when unobserved")
    return {
        "value": None,
        "evidence_strength": 0.0,
        "evidence_source": "unobserved",
        "uncertainty": 1.0,
        "source_stage": PRONUNCIATION_SOURCE_STAGE,
        "observed": False,
        "mastery_claimed": False,
    }


def build_pronunciation_evidence(
    self_observation: Optional[str],
    *,
    confidence: Optional[float] = None,
    evidence_strength: Optional[float] = None,
) -> Dict[str, Any]:
    """Build one deterministic pronunciation row without media or transcript data.

    ``confidence`` remains distinct from pronunciation performance.  The exact v2
    mastery row has an uncertainty field rather than a second confidence field, so
    the bounded mapping is ``uncertainty = 1 - confidence``.
    """

    if self_observation in {None, "unobserved", "omitted"}:
        if confidence is not None or evidence_strength not in {None, 0, 0.0}:
            fail(
                "unobserved_evidence",
                "$",
                "unobserved pronunciation cannot carry confidence or evidence strength",
            )
        return validate_pronunciation_evidence(
            {
                "value": None,
                "evidence_strength": 0.0,
                "evidence_source": "unobserved",
                "uncertainty": 1.0,
                "source_stage": PRONUNCIATION_SOURCE_STAGE,
                "observed": False,
                "mastery_claimed": False,
            }
        )

    if self_observation not in PRONUNCIATION_SELF_OBSERVATIONS:
        fail("self_observation", "$.self_observation", "is unsupported")
    if confidence is None:
        fail("required", "$.confidence", "is required for an observed pronunciation row")
    if evidence_strength is None:
        fail("required", "$.evidence_strength", "is required for an observed pronunciation row")
    bounded_confidence = _finite_number(confidence, "$.confidence")
    strength = _finite_number(evidence_strength, "$.evidence_strength")
    if strength <= 0:
        fail("observed_evidence", "$.evidence_strength", "must be greater than zero")
    return validate_pronunciation_evidence(
        {
            "value": PRONUNCIATION_SELF_OBSERVATIONS[self_observation],
            "evidence_strength": strength,
            "evidence_source": "self_report",
            "uncertainty": round(1.0 - bounded_confidence, 4),
            "source_stage": PRONUNCIATION_SOURCE_STAGE,
            "observed": True,
            "mastery_claimed": False,
        }
    )


def canonical_pronunciation_receipt(value: Mapping[str, Any]) -> str:
    """Serialize only the validated coded row in stable key order."""

    return json.dumps(
        validate_pronunciation_evidence(value),
        ensure_ascii=True,
        allow_nan=False,
        separators=(",", ":"),
        sort_keys=True,
    )


__all__ = [
    "PRONUNCIATION_EVIDENCE_SCHEMA",
    "PRONUNCIATION_ROW_FIELDS",
    "PRONUNCIATION_SELF_OBSERVATIONS",
    "build_pronunciation_evidence",
    "canonical_pronunciation_receipt",
    "validate_pronunciation_evidence",
]
