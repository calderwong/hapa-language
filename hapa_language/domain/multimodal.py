"""Strict multimodal timeline contract with truthful missing-media boundaries."""

from __future__ import annotations

import copy
import re
from typing import Any, Dict, Mapping, Optional

from ..contracts import (
    fail,
    reject_unknown_fields,
    require_fields,
    require_list,
    require_mapping,
    require_number,
    require_string,
    require_unique_strings,
    validate_extensions,
    validate_identity,
    validate_version_ref,
)


SCHEMA_VERSION = "hapa.language.multimodal-timeline.v1"
TIER_KINDS = (
    "speech",
    "prosody",
    "hands",
    "head",
    "gaze",
    "face",
    "posture",
    "phase",
    "function",
    "interpretation",
)
PHASE_VALUES = frozenset({"preparation", "stroke", "hold", "retraction"})
RECORD_KINDS = frozenset({"production_candidate", "synthetic_protocol_fixture"})
LANGUAGE_MODALITIES = frozenset({"spoken", "signed", "written", "multimodal"})
PROVENANCE_KINDS = frozenset(
    {"missing", "synthetic_protocol", "source_annotation", "derived", "candidate_claim"}
)
LANGUAGE_RE = re.compile(r"^[A-Za-z]{2,8}(?:-[A-Za-z0-9]{1,8})*$")
ARTIFACT_RE = re.compile(r"^urn:hapa:language:artifact:(?:raw|derived):sha256:[0-9a-f]{64}$")


def _optional_string(value: Any, path: str) -> Optional[str]:
    if value is None:
        return None
    return require_string(value, path)


def _boolean(value: Any, path: str) -> bool:
    if not isinstance(value, bool):
        fail("type", path, "must be boolean")
    return value


def _time(value: Any, path: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        fail("time_bound", path, "must be a non-negative integer millisecond value")
    return value


def _record_ref(identity: Mapping[str, Any]) -> Dict[str, str]:
    return {"global_id": identity["global_id"], "version": identity["version"]}


def _same_ref(actual: Mapping[str, str], expected: Mapping[str, str], path: str) -> None:
    if dict(actual) != dict(expected):
        fail("version_ref", path, "must reference the exact independently versioned record")


def _provenance(value: Any, path: str) -> Dict[str, Any]:
    item = require_mapping(value, path)
    fields = {"kind", "source_id", "actor_id", "method", "truth_state", "confidence"}
    require_fields(item, fields, path)
    reject_unknown_fields(item, fields, path, allow_extensions=False)
    kind = require_string(item["kind"], f"{path}.kind")
    if kind not in PROVENANCE_KINDS:
        fail("provenance_kind", f"{path}.kind", "has an unsupported provenance class")
    confidence = item["confidence"]
    if confidence is not None:
        confidence = require_number(confidence, f"{path}.confidence")
        if confidence < 0 or confidence > 1:
            fail("confidence", f"{path}.confidence", "must be between 0 and 1")
    return {
        "kind": kind,
        "source_id": _optional_string(item["source_id"], f"{path}.source_id"),
        "actor_id": _optional_string(item["actor_id"], f"{path}.actor_id"),
        "method": require_string(item["method"], f"{path}.method"),
        "truth_state": require_string(item["truth_state"], f"{path}.truth_state"),
        "confidence": confidence,
    }


def _language(value: Any, path: str) -> Dict[str, str]:
    item = require_mapping(value, path)
    fields = {"code", "label", "modality", "role"}
    require_fields(item, fields, path)
    reject_unknown_fields(item, fields, path, allow_extensions=False)
    code = require_string(item["code"], f"{path}.code")
    if not LANGUAGE_RE.fullmatch(code):
        fail("language_code", f"{path}.code", "must be a bounded BCP-47-like code")
    modality = require_string(item["modality"], f"{path}.modality")
    if modality not in LANGUAGE_MODALITIES:
        fail("language_modality", f"{path}.modality", "has an unsupported language modality")
    return {
        "code": code,
        "label": require_string(item["label"], f"{path}.label"),
        "modality": modality,
        "role": require_string(item["role"], f"{path}.role"),
    }


def _segment(value: Any, path: str, tier_kind: str, duration_ms: Optional[int]) -> Dict[str, Any]:
    item = require_mapping(value, path)
    fields = {"segment_id", "start_ms", "end_ms", "value", "provenance", "extensions"}
    require_fields(item, fields, path)
    reject_unknown_fields(item, fields, path)
    start = _time(item["start_ms"], f"{path}.start_ms")
    end = _time(item["end_ms"], f"{path}.end_ms")
    if end <= start:
        fail("time_order", path, "end_ms must be greater than start_ms")
    if duration_ms is None or end > duration_ms:
        fail("time_range", path, "segment bounds require and must fit the returned duration")
    segment_value = require_string(item["value"], f"{path}.value")
    if tier_kind == "phase" and segment_value not in PHASE_VALUES:
        fail("phase_value", f"{path}.value", "must use preparation, stroke, hold, or retraction")
    return {
        "segment_id": require_string(item["segment_id"], f"{path}.segment_id"),
        "start_ms": start,
        "end_ms": end,
        "value": segment_value,
        "provenance": _provenance(item["provenance"], f"{path}.provenance"),
        "extensions": validate_extensions(item["extensions"], f"{path}.extensions"),
    }


def _tier(value: Any, path: str, duration_ms: Optional[int]) -> Dict[str, Any]:
    item = require_mapping(value, path)
    fields = {"tier_id", "kind", "label", "provenance", "segments", "extensions"}
    require_fields(item, fields, path)
    reject_unknown_fields(item, fields, path)
    kind = require_string(item["kind"], f"{path}.kind")
    if kind not in TIER_KINDS:
        fail(
            "timeline_tier",
            f"{path}.kind",
            "must be a multimodal annotation tier; signed languages are language records",
        )
    tier_id = require_string(item["tier_id"], f"{path}.tier_id")
    if tier_id != kind:
        fail("tier_identity", f"{path}.tier_id", "must equal the canonical tier kind")
    segments = [
        _segment(raw, f"{path}.segments[{index}]", kind, duration_ms)
        for index, raw in enumerate(require_list(item["segments"], f"{path}.segments"))
    ]
    return {
        "tier_id": tier_id,
        "kind": kind,
        "label": require_string(item["label"], f"{path}.label"),
        "provenance": _provenance(item["provenance"], f"{path}.provenance"),
        "segments": segments,
        "extensions": validate_extensions(item["extensions"], f"{path}.extensions"),
    }


def validate_multimodal_timeline(value: Any) -> Dict[str, Any]:
    """Validate and normalize one independently versioned multimodal record set."""

    item = require_mapping(value, "$")
    fields = {
        "schema_version",
        "identity",
        "candidate_code",
        "record_kind",
        "truth_state",
        "duration_ms",
        "languages",
        "raw_media",
        "annotations",
        "derived_pose",
        "claims",
        "captions",
        "extensions",
    }
    require_fields(item, fields, "$")
    reject_unknown_fields(item, fields, "$")
    if item["schema_version"] != SCHEMA_VERSION:
        fail("schema_version", "$.schema_version", "must use the multimodal timeline v1 contract")
    identity = validate_identity(item["identity"], "$.identity")
    if identity["entity_kind"] != "multimodal_timeline":
        fail("entity_kind", "$.identity.entity_kind", "must be multimodal_timeline")
    candidate_code = require_string(item["candidate_code"], "$.candidate_code")
    if not re.fullmatch(r"C[0-9]{2}", candidate_code):
        fail("candidate_code", "$.candidate_code", "must use a C00 candidate code")
    record_kind = require_string(item["record_kind"], "$.record_kind")
    if record_kind not in RECORD_KINDS:
        fail("record_kind", "$.record_kind", "has an unsupported record kind")
    truth_state = require_string(item["truth_state"], "$.truth_state")
    duration_ms = item["duration_ms"]
    if duration_ms is not None:
        duration_ms = _time(duration_ms, "$.duration_ms")
        if duration_ms == 0 or duration_ms > 86_400_000:
            fail("time_range", "$.duration_ms", "must be between 1 ms and 24 hours")

    languages = [
        _language(raw, f"$.languages[{index}]")
        for index, raw in enumerate(require_list(item["languages"], "$.languages"))
    ]
    if not languages:
        fail("min_items", "$.languages", "must name at least one language record")
    language_codes = [row["code"] for row in languages]
    if len(language_codes) != len(set(language_codes)):
        fail("unique", "$.languages", "must not repeat a language code")

    raw = require_mapping(item["raw_media"], "$.raw_media")
    raw_fields = {
        "identity", "artifact_id", "availability", "playable", "media_type",
        "license_id", "source_id", "truth_state", "extensions",
    }
    require_fields(raw, raw_fields, "$.raw_media")
    reject_unknown_fields(raw, raw_fields, "$.raw_media")
    raw_identity = validate_identity(raw["identity"], "$.raw_media.identity")
    if raw_identity["entity_kind"] != "raw_media_slot":
        fail("entity_kind", "$.raw_media.identity.entity_kind", "must be raw_media_slot")
    artifact_id = _optional_string(raw["artifact_id"], "$.raw_media.artifact_id")
    if artifact_id is not None and not ARTIFACT_RE.fullmatch(artifact_id):
        fail("artifact_id", "$.raw_media.artifact_id", "must be a canonical raw/derived artifact ID")
    raw_availability = require_string(raw["availability"], "$.raw_media.availability")
    if raw_availability not in {"available", "missing", "unavailable", "synthetic_placeholder"}:
        fail("availability", "$.raw_media.availability", "has an unsupported state")
    playable = _boolean(raw["playable"], "$.raw_media.playable")
    if raw_availability != "available" and playable:
        fail("playable_media", "$.raw_media.playable", "unavailable media cannot be playable")
    if raw_availability == "available" and (not playable or artifact_id is None or raw["license_id"] is None):
        fail("playable_media", "$.raw_media", "available playback requires an artifact and explicit license")
    raw_normalized = {
        "identity": raw_identity,
        "artifact_id": artifact_id,
        "availability": raw_availability,
        "playable": playable,
        "media_type": _optional_string(raw["media_type"], "$.raw_media.media_type"),
        "license_id": _optional_string(raw["license_id"], "$.raw_media.license_id"),
        "source_id": _optional_string(raw["source_id"], "$.raw_media.source_id"),
        "truth_state": require_string(raw["truth_state"], "$.raw_media.truth_state"),
        "extensions": validate_extensions(raw["extensions"], "$.raw_media.extensions"),
    }

    annotations = require_mapping(item["annotations"], "$.annotations")
    annotation_fields = {"identity", "raw_media_ref", "truth_state", "tiers", "extensions"}
    require_fields(annotations, annotation_fields, "$.annotations")
    reject_unknown_fields(annotations, annotation_fields, "$.annotations")
    annotation_identity = validate_identity(annotations["identity"], "$.annotations.identity")
    if annotation_identity["entity_kind"] != "annotation_set":
        fail("entity_kind", "$.annotations.identity.entity_kind", "must be annotation_set")
    raw_ref = validate_version_ref(annotations["raw_media_ref"], "$.annotations.raw_media_ref")
    _same_ref(raw_ref, _record_ref(raw_identity), "$.annotations.raw_media_ref")
    tiers = [
        _tier(raw_tier, f"$.annotations.tiers[{index}]", duration_ms)
        for index, raw_tier in enumerate(require_list(annotations["tiers"], "$.annotations.tiers"))
    ]
    tier_kinds = [tier["kind"] for tier in tiers]
    if tier_kinds != list(TIER_KINDS):
        fail("timeline_tiers", "$.annotations.tiers", "must contain each canonical tier exactly once in canonical order")
    segment_ids = [segment["segment_id"] for tier in tiers for segment in tier["segments"]]
    if len(segment_ids) != len(set(segment_ids)):
        fail("unique", "$.annotations.tiers", "segment IDs must be unique across tiers")
    annotations_normalized = {
        "identity": annotation_identity,
        "raw_media_ref": raw_ref,
        "truth_state": require_string(annotations["truth_state"], "$.annotations.truth_state"),
        "tiers": tiers,
        "extensions": validate_extensions(annotations["extensions"], "$.annotations.extensions"),
    }

    derived = require_mapping(item["derived_pose"], "$.derived_pose")
    derived_fields = {"identity", "raw_media_ref", "annotation_ref", "artifact_id", "availability", "truth_state", "provenance", "extensions"}
    require_fields(derived, derived_fields, "$.derived_pose")
    reject_unknown_fields(derived, derived_fields, "$.derived_pose")
    derived_identity = validate_identity(derived["identity"], "$.derived_pose.identity")
    if derived_identity["entity_kind"] != "derived_pose":
        fail("entity_kind", "$.derived_pose.identity.entity_kind", "must be derived_pose")
    derived_raw_ref = validate_version_ref(derived["raw_media_ref"], "$.derived_pose.raw_media_ref")
    derived_annotation_ref = validate_version_ref(derived["annotation_ref"], "$.derived_pose.annotation_ref")
    _same_ref(derived_raw_ref, _record_ref(raw_identity), "$.derived_pose.raw_media_ref")
    _same_ref(derived_annotation_ref, _record_ref(annotation_identity), "$.derived_pose.annotation_ref")
    derived_artifact = _optional_string(derived["artifact_id"], "$.derived_pose.artifact_id")
    if derived_artifact is not None and not ARTIFACT_RE.fullmatch(derived_artifact):
        fail("artifact_id", "$.derived_pose.artifact_id", "must be a canonical derived artifact ID")
    derived_availability = require_string(derived["availability"], "$.derived_pose.availability")
    if derived_availability not in {"available", "unavailable", "synthetic_placeholder"}:
        fail("availability", "$.derived_pose.availability", "has an unsupported state")
    derived_normalized = {
        "identity": derived_identity,
        "raw_media_ref": derived_raw_ref,
        "annotation_ref": derived_annotation_ref,
        "artifact_id": derived_artifact,
        "availability": derived_availability,
        "truth_state": require_string(derived["truth_state"], "$.derived_pose.truth_state"),
        "provenance": _provenance(derived["provenance"], "$.derived_pose.provenance"),
        "extensions": validate_extensions(derived["extensions"], "$.derived_pose.extensions"),
    }

    claims = require_mapping(item["claims"], "$.claims")
    claim_fields = {"identity", "annotation_ref", "claim_ids", "truth_state", "provenance", "extensions"}
    require_fields(claims, claim_fields, "$.claims")
    reject_unknown_fields(claims, claim_fields, "$.claims")
    claim_identity = validate_identity(claims["identity"], "$.claims.identity")
    if claim_identity["entity_kind"] != "timeline_claim_set":
        fail("entity_kind", "$.claims.identity.entity_kind", "must be timeline_claim_set")
    claim_annotation_ref = validate_version_ref(claims["annotation_ref"], "$.claims.annotation_ref")
    _same_ref(claim_annotation_ref, _record_ref(annotation_identity), "$.claims.annotation_ref")
    claims_normalized = {
        "identity": claim_identity,
        "annotation_ref": claim_annotation_ref,
        "claim_ids": require_unique_strings(claims["claim_ids"], "$.claims.claim_ids"),
        "truth_state": require_string(claims["truth_state"], "$.claims.truth_state"),
        "provenance": _provenance(claims["provenance"], "$.claims.provenance"),
        "extensions": validate_extensions(claims["extensions"], "$.claims.extensions"),
    }

    captions = require_mapping(item["captions"], "$.captions")
    caption_fields = {"status", "language_code", "cues"}
    require_fields(captions, caption_fields, "$.captions")
    reject_unknown_fields(captions, caption_fields, "$.captions", allow_extensions=False)
    caption_language = _optional_string(captions["language_code"], "$.captions.language_code")
    if caption_language is not None and caption_language not in language_codes:
        fail("language_ref", "$.captions.language_code", "must reference a declared language record")
    cues = []
    for index, raw_cue in enumerate(require_list(captions["cues"], "$.captions.cues")):
        path = f"$.captions.cues[{index}]"
        cue = require_mapping(raw_cue, path)
        cue_fields = {"cue_id", "start_ms", "end_ms", "text", "truth_state", "extensions"}
        require_fields(cue, cue_fields, path)
        reject_unknown_fields(cue, cue_fields, path)
        start = _time(cue["start_ms"], f"{path}.start_ms")
        end = _time(cue["end_ms"], f"{path}.end_ms")
        if end <= start or duration_ms is None or end > duration_ms:
            fail("time_range", path, "caption bounds require and must fit the returned duration")
        cues.append({
            "cue_id": require_string(cue["cue_id"], f"{path}.cue_id"),
            "start_ms": start,
            "end_ms": end,
            "text": require_string(cue["text"], f"{path}.text"),
            "truth_state": require_string(cue["truth_state"], f"{path}.truth_state"),
            "extensions": validate_extensions(cue["extensions"], f"{path}.extensions"),
        })
    if len({cue["cue_id"] for cue in cues}) != len(cues):
        fail("unique", "$.captions.cues", "caption cue IDs must be unique")
    caption_status = require_string(captions["status"], "$.captions.status")
    if caption_status not in {"available", "unavailable", "synthetic_non_evidence"}:
        fail("caption_status", "$.captions.status", "has an unsupported state")
    captions_normalized = {
        "status": caption_status,
        "language_code": caption_language,
        "cues": cues,
    }

    record_ids = [
        identity["global_id"], raw_identity["global_id"], annotation_identity["global_id"],
        derived_identity["global_id"], claim_identity["global_id"],
    ]
    if len(record_ids) != len(set(record_ids)):
        fail("independent_identity", "$", "timeline, media, annotation, pose, and claims must have distinct identities")

    if record_kind == "production_candidate":
        if truth_state != "candidate_media_unavailable":
            fail("truth_state", "$.truth_state", "production C08 must remain candidate_media_unavailable")
        if raw_normalized["truth_state"] != "licensed_natural_video_missing":
            fail("truth_state", "$.raw_media.truth_state", "production raw media must remain explicitly missing")
        if annotations_normalized["truth_state"] != "annotation_skeleton_no_evidence":
            fail("truth_state", "$.annotations.truth_state", "production annotations must remain a no-evidence skeleton")
        if derived_normalized["truth_state"] != "no_raw_media_no_pose_derived":
            fail("truth_state", "$.derived_pose.truth_state", "production pose must remain explicitly unavailable")
        if claims_normalized["truth_state"] != "candidate_text_claims_not_time_aligned":
            fail("truth_state", "$.claims.truth_state", "production text claims must remain explicitly not time-aligned")
        if (
            duration_ms is not None
            or raw_availability not in {"missing", "unavailable"}
            or playable
            or artifact_id is not None
            or raw_normalized["media_type"] is not None
            or raw_normalized["license_id"] is not None
            or raw_normalized["source_id"] is not None
        ):
            fail("production_media_boundary", "$.raw_media", "production candidate cannot expose invented timing or playable media")
        if any(tier["segments"] for tier in tiers):
            fail("production_timing", "$.annotations.tiers", "production candidate cannot invent annotation timing")
        if any(
            tier["provenance"]["kind"] != "missing"
            or tier["provenance"]["truth_state"] != "unavailable_no_assertion"
            for tier in tiers
        ):
            fail("production_provenance", "$.annotations.tiers", "production tiers must retain missing/no-assertion provenance")
        if cues or captions_normalized["status"] != "unavailable":
            fail("production_captions", "$.captions", "captions remain unavailable without licensed media")
        if derived_artifact is not None or derived_normalized["availability"] != "unavailable":
            fail("derived_pose_boundary", "$.derived_pose", "derived pose remains unavailable without raw media")
        if derived_normalized["provenance"]["kind"] != "missing":
            fail("derived_pose_provenance", "$.derived_pose.provenance", "missing media requires missing derived-pose provenance")
        if (
            claims_normalized["provenance"]["kind"] != "candidate_claim"
            or claims_normalized["provenance"]["truth_state"] != "candidate_not_accepted_for_teaching"
        ):
            fail("claim_provenance", "$.claims.provenance", "production claims must remain candidate and not accepted for teaching")
    else:
        if truth_state != "synthetic_protocol_non_evidence":
            fail("truth_state", "$.truth_state", "synthetic fixture must remain explicitly non-evidence")
        if raw_normalized["truth_state"] != "no_media_bytes_protocol_geometry_only":
            fail("truth_state", "$.raw_media.truth_state", "synthetic raw slot must remain media-free protocol geometry")
        if annotations_normalized["truth_state"] != "synthetic_protocol_non_evidence":
            fail("truth_state", "$.annotations.truth_state", "synthetic annotations must remain explicitly non-evidence")
        if derived_normalized["truth_state"] != "synthetic_geometry_not_pose_extraction":
            fail("truth_state", "$.derived_pose.truth_state", "synthetic pose must remain explicitly not extracted")
        if claims_normalized["truth_state"] != "no_claims_fixture":
            fail("truth_state", "$.claims.truth_state", "synthetic claim layer must remain empty fixture state")
        if duration_ms is None or raw_availability != "synthetic_placeholder" or playable or artifact_id is not None:
            fail("synthetic_media_boundary", "$.raw_media", "synthetic fixture is geometry only and never playable media")
        if claims_normalized["claim_ids"]:
            fail("synthetic_claim", "$.claims.claim_ids", "synthetic protocol fixtures cannot carry claims")
        if any(tier["segments"] for tier in tiers if tier["kind"] in {"function", "interpretation"}):
            fail("synthetic_interpretation", "$.annotations.tiers", "synthetic geometry cannot invent function or cultural interpretation")
        for tier in tiers:
            if tier["provenance"]["kind"] != "synthetic_protocol" or not tier["provenance"]["truth_state"].startswith("non_evidence"):
                fail("synthetic_provenance", "$.annotations.tiers", "every synthetic tier must be labeled non-evidence")
            for segment in tier["segments"]:
                if segment["provenance"]["kind"] != "synthetic_protocol" or segment["provenance"]["truth_state"] != "non_evidence":
                    fail("synthetic_provenance", "$.annotations.tiers", "every synthetic segment must be labeled non-evidence")
        if captions_normalized["status"] != "synthetic_non_evidence":
            fail("synthetic_caption", "$.captions.status", "synthetic captions must retain their non-evidence state")
        if any(cue["truth_state"] != "non_evidence" for cue in cues):
            fail("synthetic_caption", "$.captions.cues", "synthetic captions must be labeled non-evidence")
        if (
            derived_normalized["availability"] != "synthetic_placeholder"
            or derived_artifact is not None
            or derived_normalized["provenance"]["kind"] != "synthetic_protocol"
            or derived_normalized["provenance"]["truth_state"] != "non_evidence"
            or claims_normalized["provenance"]["kind"] != "synthetic_protocol"
            or claims_normalized["provenance"]["truth_state"] != "non_evidence"
        ):
            fail("synthetic_provenance", "$", "synthetic pose and claim records must retain protocol provenance")

    return {
        "schema_version": SCHEMA_VERSION,
        "identity": identity,
        "candidate_code": candidate_code,
        "record_kind": record_kind,
        "truth_state": truth_state,
        "duration_ms": duration_ms,
        "languages": languages,
        "raw_media": raw_normalized,
        "annotations": annotations_normalized,
        "derived_pose": derived_normalized,
        "claims": claims_normalized,
        "captions": captions_normalized,
        "extensions": validate_extensions(item["extensions"], "$.extensions"),
    }


def clone_multimodal_timeline(value: Any) -> Dict[str, Any]:
    """Return a validated detached value for adapters that need a safe projection."""

    return copy.deepcopy(validate_multimodal_timeline(value))
