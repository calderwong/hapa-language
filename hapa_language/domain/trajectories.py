"""Learner-owned conceptual-transfer hypotheses and private trajectories.

Transfer records are append-only, revisable explanations of coded evidence.  They
are never promoted to facts about a learner.  Trajectory projections are
deterministic, preserve form/concept separation, and exclude raw practice data.
"""

from __future__ import annotations

import copy
from datetime import datetime, timezone
import math
import re
import unicodedata
from typing import AbstractSet, Any, Dict, Mapping, Optional, Sequence, Tuple

from ..contracts import (
    fail,
    reject_unknown_fields,
    require_fields,
    require_list,
    require_mapping,
    require_number,
    require_string,
    validate_extensions,
)
from .learning import TRAJECTORY_STAGE_ORDER, validate_learner_event


TRANSFER_HYPOTHESIS_SCHEMA = "hapa.language.transfer-hypothesis.v1"
TRAJECTORY_PROJECTION_SCHEMA = "hapa.language.learning-trajectory.v1"
TRANSFER_TRUTH_STATUS = "revisable_hypothesis_not_personal_fact"
TRAJECTORY_ORDERING_RULE = "observed_at_then_event_id"
TRANSFER_STATUSES = frozenset({"candidate", "revised", "rejected", "withdrawn"})
LEARNER_POSITIONS = frozenset({"unreviewed", "confirmed", "disputed", "rejected"})
TRANSFER_RELATIONS = frozenset(
    {"possible_influence", "possible_interference", "possible_bridge", "alternative_explanation"}
)
EVIDENCE_ERROR_DOMAINS = frozenset({"linguistic_form", "conceptual_framing"})
TRANSFER_HYPOTHESIS_FIELDS = frozenset(
    {
        "schema_version",
        "hypothesis_id",
        "learner_id",
        "card_id",
        "lesson_id",
        "target_language",
        "concept_domain",
        "statement_code",
        "known_language_patterns",
        "status",
        "learner_position",
        "confidence",
        "evidence_ids",
        "counterevidence_ids",
        "revision_of",
        "recorded_at",
        "truth_status",
        "privacy_class",
        "export_class",
        "extensions",
    }
)
TRAJECTORY_PROJECTION_FIELDS = frozenset(
    {
        "schema_version",
        "learner_id",
        "card_id",
        "lesson_ids",
        "lesson_versions",
        "known_languages",
        "target_language",
        "pivot_language",
        "events",
        "trajectory",
        "errors",
        "transfer_hypotheses",
        "hypothesis_lineage",
        "truth",
        "excluded_private_fields",
        "privacy_class",
        "export_class",
    }
)

_SAFE_CODE = re.compile(r"^[a-z][a-z0-9_.:-]{0,63}$")
_SAFE_IDENTIFIER = re.compile(r"^[A-Za-z0-9._:/-]{1,200}$")
_UTC_TIMESTAMP = re.compile(
    r"^(?P<date>\d{4}-\d{2}-\d{2})T(?P<time>\d{2}:\d{2}:\d{2})(?P<fraction>\.\d{1,6})?Z$"
)


def _exact(value: Any, fields: AbstractSet[str], path: str) -> Mapping[str, Any]:
    item = require_mapping(value, path)
    require_fields(item, fields, path)
    reject_unknown_fields(item, fields, path, allow_extensions=False)
    return item


def _identifier(value: Any, path: str) -> str:
    result = require_string(value, path)
    if not _SAFE_IDENTIFIER.fullmatch(result):
        fail("identifier", path, "must use bounded safe identifier characters")
    return result


def _identifier_list(value: Any, path: str, *, allow_empty: bool) -> list[str]:
    rows = require_list(value, path)
    if not allow_empty and not rows:
        fail("min_items", path, "must contain at least one evidence identifier")
    if len(rows) > 64:
        fail("max_items", path, "must contain at most 64 evidence identifiers")
    result = [_identifier(row, "%s[%d]" % (path, index)) for index, row in enumerate(rows)]
    if len(result) != len(set(result)):
        fail("unique", path, "must not contain duplicate evidence identifiers")
    return sorted(result)


def _code(value: Any, path: str) -> str:
    result = require_string(value, path)
    if not _SAFE_CODE.fullmatch(result):
        fail("coded_hypothesis", path, "must use a bounded lower-case code")
    return result


def _nullable_identifier(value: Any, path: str) -> Optional[str]:
    return None if value is None else _identifier(value, path)


def _language(value: Any, path: str) -> str:
    result = unicodedata.normalize("NFC", require_string(value, path))
    if result != result.strip() or len(result) > 64 or any(ord(char) < 32 or ord(char) == 127 for char in result):
        fail("language_label", path, "must be a bounded visible language or variety label without edge whitespace")
    return result


def _timestamp(value: Any, path: str) -> str:
    result = require_string(value, path)
    parsed = _timestamp_value(result, path=path)
    if parsed.utcoffset() != timezone.utc.utcoffset(parsed):
        fail("timestamp", path, "must use UTC")
    parsed = parsed.astimezone(timezone.utc)
    rendered = parsed.strftime("%Y-%m-%dT%H:%M:%S")
    if parsed.microsecond:
        rendered += "." + ("%06d" % parsed.microsecond).rstrip("0")
    return rendered + "Z"


def _timestamp_value(value: str, *, path: str = "$") -> datetime:
    # Python 3.9 accepts only three- or six-digit fractional seconds in
    # ``fromisoformat``.  Canonical contract timestamps intentionally trim
    # trailing zeroes, so restore a six-digit parse representation here.
    match = _UTC_TIMESTAMP.fullmatch(value)
    if match is None:
        fail(
            "timestamp",
            path,
            "must be a canonical UTC RFC 3339 timestamp ending in Z",
        )
    fraction = match.group("fraction")
    padded = ""
    if fraction is not None:
        padded = "." + fraction[1:].ljust(6, "0")
    try:
        return datetime.fromisoformat(
            "%sT%s%s+00:00"
            % (match.group("date"), match.group("time"), padded)
        )
    except ValueError:
        fail("timestamp", path, "must contain a valid calendar date and time")


def _boolean(value: Any, path: str) -> bool:
    if not isinstance(value, bool):
        fail("type", path, "must be boolean")
    return value


def validate_transfer_hypothesis(value: Any) -> Dict[str, Any]:
    """Validate a coded private hypothesis without upgrading it to a fact."""

    item = _exact(value, TRANSFER_HYPOTHESIS_FIELDS, "$")
    if item["schema_version"] != TRANSFER_HYPOTHESIS_SCHEMA:
        fail("schema_version", "$.schema_version", "must use the transfer-hypothesis schema")
    if item["truth_status"] != TRANSFER_TRUTH_STATUS:
        fail("truth_status", "$.truth_status", "must preserve the revisable-hypothesis boundary")

    patterns = require_list(item["known_language_patterns"], "$.known_language_patterns")
    if not patterns or len(patterns) > 12:
        fail("known_language_patterns", "$.known_language_patterns", "must contain one through twelve patterns")
    normalized_patterns = []
    seen_patterns = set()
    pattern_fields = {"language", "pattern_code", "relation"}
    for index, raw in enumerate(patterns):
        path = "$.known_language_patterns[%d]" % index
        pattern = _exact(raw, pattern_fields, path)
        relation = require_string(pattern["relation"], path + ".relation")
        if relation not in TRANSFER_RELATIONS:
            fail("transfer_relation", path + ".relation", "is unsupported")
        normalized = {
            "language": _language(pattern["language"], path + ".language"),
            "pattern_code": _code(pattern["pattern_code"], path + ".pattern_code"),
            "relation": relation,
        }
        key = (normalized["language"].casefold(), normalized["pattern_code"], relation)
        if key in seen_patterns:
            fail("unique", path, "must not duplicate a known-language pattern")
        seen_patterns.add(key)
        normalized_patterns.append(normalized)
    normalized_patterns.sort(
        key=lambda row: (row["language"].casefold(), row["language"], row["pattern_code"], row["relation"])
    )

    status = require_string(item["status"], "$.status")
    if status not in TRANSFER_STATUSES:
        fail("transfer_status", "$.status", "is unsupported")
    learner_position = require_string(item["learner_position"], "$.learner_position")
    if learner_position not in LEARNER_POSITIONS:
        fail("learner_position", "$.learner_position", "is unsupported")
    if (learner_position == "rejected") != (status == "rejected"):
        fail("learner_position", "$.learner_position", "rejected status and learner position must agree")

    revision_of = _nullable_identifier(item["revision_of"], "$.revision_of")
    if status == "candidate" and revision_of is not None:
        fail("revision_state", "$.revision_of", "a first candidate cannot revise another hypothesis")
    if status != "candidate" and revision_of is None:
        fail("revision_state", "$.revision_of", "a revised, rejected, or withdrawn state must name its prior hypothesis")

    confidence = require_number(item["confidence"], "$.confidence")
    if not math.isfinite(confidence) or confidence < 0 or confidence > 1:
        fail("confidence", "$.confidence", "must be finite and within [0,1]")
    evidence_ids = _identifier_list(item["evidence_ids"], "$.evidence_ids", allow_empty=False)
    counterevidence_ids = _identifier_list(item["counterevidence_ids"], "$.counterevidence_ids", allow_empty=True)
    if set(evidence_ids) & set(counterevidence_ids):
        fail("evidence_role", "$.counterevidence_ids", "evidence cannot also be counterevidence")
    if item["privacy_class"] != "private_learner":
        fail("private_custody", "$.privacy_class", "transfer hypotheses are private learner data")
    if item["export_class"] not in {"never", "private_backup"}:
        fail("private_export", "$.export_class", "transfer hypotheses cannot enter a public feed")

    return {
        "schema_version": TRANSFER_HYPOTHESIS_SCHEMA,
        "hypothesis_id": _identifier(item["hypothesis_id"], "$.hypothesis_id"),
        "learner_id": _identifier(item["learner_id"], "$.learner_id"),
        "card_id": _identifier(item["card_id"], "$.card_id"),
        "lesson_id": _nullable_identifier(item["lesson_id"], "$.lesson_id"),
        "target_language": _language(item["target_language"], "$.target_language"),
        "concept_domain": _code(item["concept_domain"], "$.concept_domain"),
        "statement_code": _code(item["statement_code"], "$.statement_code"),
        "known_language_patterns": normalized_patterns,
        "status": status,
        "learner_position": learner_position,
        "confidence": confidence,
        "evidence_ids": evidence_ids,
        "counterevidence_ids": counterevidence_ids,
        "revision_of": revision_of,
        "recorded_at": _timestamp(item["recorded_at"], "$.recorded_at"),
        "truth_status": TRANSFER_TRUTH_STATUS,
        "privacy_class": "private_learner",
        "export_class": item["export_class"],
        "extensions": validate_extensions(item["extensions"], "$.extensions"),
    }


def _check_revision_pair(before: Mapping[str, Any], after: Mapping[str, Any]) -> None:
    if before["status"] in {"rejected", "withdrawn"}:
        fail("terminal_hypothesis", "$.previous.status", "a rejected or withdrawn hypothesis cannot be revised")
    if after["hypothesis_id"] == before["hypothesis_id"]:
        fail("revision_lineage", "$.revision.hypothesis_id", "a revision must have a new identifier")
    if after["revision_of"] != before["hypothesis_id"]:
        fail("revision_lineage", "$.revision.revision_of", "must reference the immediately prior hypothesis")
    for field in ("learner_id", "card_id", "lesson_id", "target_language", "concept_domain"):
        if after[field] != before[field]:
            fail("revision_scope", "$.revision." + field, "cannot change across a hypothesis revision")
    if _timestamp_value(after["recorded_at"]) <= _timestamp_value(before["recorded_at"]):
        fail("revision_time", "$.revision.recorded_at", "must be later than the immediately prior hypothesis")


def revise_transfer_hypothesis(previous: Mapping[str, Any], revision: Mapping[str, Any]) -> Dict[str, Any]:
    """Validate an append-only revision while preserving learner/Card scope."""

    before = validate_transfer_hypothesis(previous)
    after = validate_transfer_hypothesis(revision)
    _check_revision_pair(before, after)
    return after


def _validate_lineage(hypotheses: Sequence[Dict[str, Any]]) -> Tuple[Dict[str, Dict[str, Any]], Dict[str, list[str]]]:
    by_id = {hypothesis["hypothesis_id"]: hypothesis for hypothesis in hypotheses}
    children: Dict[str, list[str]] = {hypothesis_id: [] for hypothesis_id in by_id}
    for hypothesis in hypotheses:
        parent_id = hypothesis["revision_of"]
        if parent_id is None:
            continue
        if parent_id not in by_id:
            fail("lineage_missing_parent", "$.transfer_hypotheses", "every revision must include its prior hypothesis")
        children[parent_id].append(hypothesis["hypothesis_id"])

    for parent_id, child_ids in children.items():
        if len(child_ids) > 1:
            fail("lineage_fork", "$.transfer_hypotheses", "hypothesis %s has more than one direct revision" % parent_id)

    # Detect a cycle before timestamp checks so the epistemic failure is explicit.
    for hypothesis_id in sorted(by_id):
        visited = set()
        current_id: Optional[str] = hypothesis_id
        while current_id is not None:
            if current_id in visited:
                fail("lineage_cycle", "$.transfer_hypotheses", "revision lineage must be acyclic")
            visited.add(current_id)
            current_id = by_id[current_id]["revision_of"]

    for hypothesis in hypotheses:
        parent_id = hypothesis["revision_of"]
        if parent_id is not None:
            _check_revision_pair(by_id[parent_id], hypothesis)

    root_signatures = set()
    for hypothesis in hypotheses:
        if hypothesis["revision_of"] is not None:
            continue
        signature = (
            hypothesis["learner_id"],
            hypothesis["card_id"],
            hypothesis["lesson_id"],
            hypothesis["target_language"].casefold(),
            hypothesis["concept_domain"],
            hypothesis["statement_code"],
            tuple(
                (row["language"].casefold(), row["pattern_code"], row["relation"])
                for row in hypothesis["known_language_patterns"]
            ),
        )
        if signature in root_signatures:
            fail("duplicate_hypothesis_root", "$.transfer_hypotheses", "identical candidates must share one revision chain")
        root_signatures.add(signature)
    return by_id, children


def validate_transfer_hypothesis_lineage(
    values: Sequence[Mapping[str, Any]],
) -> Tuple[list[Dict[str, Any]], Dict[str, Dict[str, Any]], Dict[str, list[str]]]:
    """Validate one complete append-only hypothesis collection and its heads."""

    if isinstance(values, (str, bytes)) or not isinstance(values, Sequence):
        fail("type", "$.transfer_hypotheses", "must be an array of transfer hypotheses")
    hypotheses = [validate_transfer_hypothesis(value) for value in values]
    hypothesis_ids = [value["hypothesis_id"] for value in hypotheses]
    if len(hypothesis_ids) != len(set(hypothesis_ids)):
        fail("unique", "$.transfer_hypotheses", "must not repeat hypothesis IDs")
    by_id, children = _validate_lineage(hypotheses)
    return hypotheses, by_id, children


def _lineage_metadata(
    hypothesis_id: str,
    by_id: Mapping[str, Dict[str, Any]],
    children: Mapping[str, list[str]],
) -> Dict[str, Any]:
    depth = 0
    root_id = hypothesis_id
    while by_id[root_id]["revision_of"] is not None:
        root_id = str(by_id[root_id]["revision_of"])
        depth += 1
    return {
        "root_hypothesis_id": root_id,
        "revision_depth": depth,
        "is_current_head": not children[hypothesis_id],
    }


def _canonical_stage_prefix(events: Sequence[Dict[str, Any]]) -> list[str]:
    cursor = 0
    for event in events:
        if cursor < len(TRAJECTORY_STAGE_ORDER) and event["stage"] == TRAJECTORY_STAGE_ORDER[cursor]:
            cursor += 1
    return list(TRAJECTORY_STAGE_ORDER[:cursor])


def project_learning_trajectory(
    practice_events: Sequence[Mapping[str, Any]],
    transfer_hypotheses: Sequence[Mapping[str, Any]],
    *,
    known_languages: Sequence[str],
    target_language: str,
) -> Dict[str, Any]:
    """Return a deterministic private projection with no raw attempt or media payload."""

    if isinstance(practice_events, (str, bytes)) or not isinstance(practice_events, Sequence):
        fail("type", "$.practice_events", "must be an array of practice events")
    events = []
    for index, raw_event in enumerate(practice_events):
        event = validate_learner_event(raw_event)
        event["observed_at"] = _timestamp(event["observed_at"], "$.practice_events[%d].observed_at" % index)
        events.append(event)
    if not events:
        fail("trajectory_events", "$.practice_events", "at least one practice event is required")
    event_ids = [event["event_id"] for event in events]
    if len(event_ids) != len(set(event_ids)):
        fail("unique", "$.practice_events", "must not repeat event IDs")
    for field in ("learner_id", "card_id"):
        if len({event[field] for event in events}) != 1:
            fail("trajectory_scope", "$.practice_events", "events must share " + field)
    form_taxonomy = set()
    concept_taxonomy = set()
    for index, event in enumerate(events):
        overlap = set(event["feedback"]["form_errors"]) & set(event["feedback"]["concept_errors"])
        if overlap:
            fail(
                "error_taxonomy",
                "$.practice_events[%d].feedback" % index,
                "one code cannot be both a form error and a conceptual-framing error",
            )
        form_taxonomy.update(event["feedback"]["form_errors"])
        concept_taxonomy.update(event["feedback"]["concept_errors"])
    if form_taxonomy & concept_taxonomy:
        fail(
            "error_taxonomy",
            "$.practice_events",
            "one code cannot change between form and conceptual-framing taxonomies across events",
        )

    if isinstance(known_languages, (str, bytes)) or not isinstance(known_languages, Sequence):
        fail("type", "$.known_languages", "must be an array of language or variety labels")
    languages = [_language(value, "$.known_languages[%d]" % index) for index, value in enumerate(known_languages)]
    if len(languages) > 12:
        fail("known_languages", "$.known_languages", "must contain at most twelve languages or varieties")
    if len({value.casefold() for value in languages}) != len(languages):
        fail("unique", "$.known_languages", "must not contain duplicate language labels")
    languages = sorted(languages, key=lambda value: (value.casefold(), value))
    target = _language(target_language, "$.target_language")
    language_keys = {value.casefold() for value in languages}

    if isinstance(transfer_hypotheses, (str, bytes)) or not isinstance(transfer_hypotheses, Sequence):
        fail("type", "$.transfer_hypotheses", "must be an array of transfer hypotheses")
    hypotheses, by_id, children = validate_transfer_hypothesis_lineage(
        transfer_hypotheses
    )

    event_by_id = {event["event_id"]: event for event in events}
    event_id_set = set(event_by_id)
    evidence_error_domains: Dict[str, list[str]] = {}
    for index, hypothesis in enumerate(hypotheses):
        path = "$.transfer_hypotheses[%d]" % index
        for field in ("learner_id", "card_id"):
            if hypothesis[field] != events[0][field]:
                fail("trajectory_scope", path + "." + field, "must match the practice trajectory")
        if hypothesis["target_language"].casefold() != target.casefold():
            fail("trajectory_scope", path + ".target_language", "must match the requested target language")
        for pattern in hypothesis["known_language_patterns"]:
            if pattern["language"].casefold() not in language_keys:
                fail("known_language_scope", path + ".known_language_patterns", "must reference a learner-declared language")
        referenced_ids = set(hypothesis["evidence_ids"]) | set(hypothesis["counterevidence_ids"])
        if referenced_ids - event_id_set:
            fail("trajectory_evidence", path, "references evidence outside this trajectory")
        referenced_events = [event_by_id[event_id] for event_id in referenced_ids]
        if hypothesis["lesson_id"] is not None and any(
            event["lesson_id"] != hypothesis["lesson_id"] for event in referenced_events
        ):
            fail("hypothesis_lesson_scope", path + ".lesson_id", "must match all referenced events; use null for cross-session scope")
        recorded_at = _timestamp_value(hypothesis["recorded_at"])
        if any(_timestamp_value(event["observed_at"]) > recorded_at for event in referenced_events):
            fail("future_evidence", path + ".recorded_at", "cannot precede supporting or counterevidence")

        domains = set()
        evidence_events = [event_by_id[event_id] for event_id in hypothesis["evidence_ids"]]
        for event in evidence_events:
            if event["feedback"]["form_errors"]:
                domains.add("linguistic_form")
            if event["feedback"]["concept_errors"]:
                domains.add("conceptual_framing")
        if any(
            pattern["relation"] == "possible_interference" for pattern in hypothesis["known_language_patterns"]
        ) and not domains:
            fail(
                "interference_evidence",
                path + ".evidence_ids",
                "possible interference requires coded form or conceptual-framing error evidence",
            )
        evidence_error_domains[hypothesis["hypothesis_id"]] = sorted(domains)

    ordered_events = sorted(
        events,
        key=lambda event: (_timestamp_value(event["observed_at"]), event["event_id"]),
    )
    safe_events = []
    form_errors = []
    concept_errors = []
    for sequence_index, event in enumerate(ordered_events):
        dimensions = {
            name: {
                "value": row["value"],
                "evidence_strength": row["evidence_strength"],
                "evidence_source": row["evidence_source"],
                "uncertainty": row["uncertainty"],
                "source_stage": row["source_stage"],
                "observed": row["observed"],
                "mastery_claimed": False,
            }
            for name, row in sorted(event["mastery"].items())
        }
        safe_events.append(
            {
                "event_id": event["event_id"],
                "sequence_index": sequence_index,
                "stage": event["stage"],
                "stage_ordinal": TRAJECTORY_STAGE_ORDER.index(event["stage"]) + 1,
                "observed_at": event["observed_at"],
                "lesson_id": event["lesson_id"],
                "lesson_version": event["lesson_version"],
                "outcome": event["attempt"]["outcome"],
                "response_mode": event["attempt"]["response_mode"],
                "intervention": copy.deepcopy(event["attempt"]["intervention"]),
                "feedback_codes": sorted(copy.deepcopy(event["feedback"]["codes"])),
                "dimensions": dimensions,
            }
        )
        form_errors.extend(
            {"event_id": event["event_id"], "code": code}
            for code in sorted(event["feedback"]["form_errors"])
        )
        concept_errors.extend(
            {"event_id": event["event_id"], "code": code}
            for code in sorted(event["feedback"]["concept_errors"])
        )

    observed = {event["stage"] for event in ordered_events}
    ordered_prefix = _canonical_stage_prefix(ordered_events)
    complete_stage_set = len(observed) == len(TRAJECTORY_STAGE_ORDER)
    complete_ordered_path = len(ordered_prefix) == len(TRAJECTORY_STAGE_ORDER)
    if complete_ordered_path:
        path_status = "complete_ordered"
    elif complete_stage_set:
        path_status = "all_stages_out_of_order"
    else:
        path_status = "partial"

    lineage_metadata = {
        hypothesis_id: _lineage_metadata(hypothesis_id, by_id, children)
        for hypothesis_id in by_id
    }
    ordered_hypotheses = sorted(
        hypotheses,
        key=lambda hypothesis: (
            _timestamp_value(by_id[lineage_metadata[hypothesis["hypothesis_id"]]["root_hypothesis_id"]]["recorded_at"]),
            lineage_metadata[hypothesis["hypothesis_id"]]["root_hypothesis_id"],
            lineage_metadata[hypothesis["hypothesis_id"]]["revision_depth"],
            _timestamp_value(hypothesis["recorded_at"]),
            hypothesis["hypothesis_id"],
        ),
    )
    safe_hypotheses = []
    for hypothesis in ordered_hypotheses:
        safe = {
            key: copy.deepcopy(hypothesis[key])
            for key in (
                "hypothesis_id",
                "lesson_id",
                "concept_domain",
                "statement_code",
                "known_language_patterns",
                "target_language",
                "status",
                "learner_position",
                "confidence",
                "evidence_ids",
                "counterevidence_ids",
                "revision_of",
                "recorded_at",
                "truth_status",
            )
        }
        safe["evidence_error_domains"] = evidence_error_domains[hypothesis["hypothesis_id"]]
        safe["lineage"] = lineage_metadata[hypothesis["hypothesis_id"]]
        safe_hypotheses.append(safe)

    root_ids = sorted(
        (hypothesis_id for hypothesis_id, row in by_id.items() if row["revision_of"] is None),
        key=lambda hypothesis_id: (_timestamp_value(by_id[hypothesis_id]["recorded_at"]), hypothesis_id),
    )
    head_ids = sorted(
        (hypothesis_id for hypothesis_id, child_ids in children.items() if not child_ids),
        key=lambda hypothesis_id: (
            root_ids.index(lineage_metadata[hypothesis_id]["root_hypothesis_id"]),
            lineage_metadata[hypothesis_id]["revision_depth"],
            hypothesis_id,
        ),
    )
    lesson_ids = sorted({event["lesson_id"] for event in ordered_events}, key=lambda value: (value is not None, value or ""))
    lesson_versions = sorted({event["lesson_version"] for event in ordered_events})

    projection = {
        "schema_version": TRAJECTORY_PROJECTION_SCHEMA,
        "learner_id": events[0]["learner_id"],
        "card_id": events[0]["card_id"],
        "lesson_ids": lesson_ids,
        "lesson_versions": lesson_versions,
        "known_languages": languages,
        "target_language": target,
        "pivot_language": None,
        "events": safe_events,
        "trajectory": {
            "ordering_rule": TRAJECTORY_ORDERING_RULE,
            "observed_stages": [stage for stage in TRAJECTORY_STAGE_ORDER if stage in observed],
            "unobserved_stages": [stage for stage in TRAJECTORY_STAGE_ORDER if stage not in observed],
            "coverage": round(len(observed) / len(TRAJECTORY_STAGE_ORDER), 4),
            "ordered_prefix": ordered_prefix,
            "next_expected_stage": None if complete_ordered_path else TRAJECTORY_STAGE_ORDER[len(ordered_prefix)],
            "complete_stage_set": complete_stage_set,
            "complete_ordered_path": complete_ordered_path,
            "path_status": path_status,
        },
        "errors": {"form": form_errors, "conceptual_framing": concept_errors},
        "transfer_hypotheses": safe_hypotheses,
        "hypothesis_lineage": {
            "independent_root_ids": root_ids,
            "current_head_ids": head_ids,
        },
        "truth": {
            "transfer_is_hypothesis": True,
            "hypothesis_confirmation_is_not_verification": True,
            "learner_position_is_explicit": True,
            "personal_fact_claimed": False,
            "pedagogical_proof_claimed": False,
            "independent_verification_claimed": False,
            "mastery_claimed": False,
            "known_languages_are_plural_not_primary": True,
            "completion_requires_chronological_stage_path": True,
        },
        "excluded_private_fields": [
            "private_evidence",
            "raw_attempt",
            "raw_transcript",
            "raw_audio",
            "raw_video",
            "hesitation_pattern",
        ],
        "privacy_class": "private_learner",
        "export_class": "never",
    }
    if set(projection) != set(TRAJECTORY_PROJECTION_FIELDS):
        raise AssertionError("trajectory projection fields drifted from the committed runtime contract")
    return projection
