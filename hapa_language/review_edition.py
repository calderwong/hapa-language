"""Read-only editorial pilots. Deliberately not the governed Card forge.

No corpus, learner ledger, outbox, reviewer authority or Hypercore is touched.
Stable draft IDs and byte digests let feedback name the exact proposal reviewed.
"""
from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path
from urllib.parse import urlsplit


FILES = ("pilot-01.r1.json", "pilot-02.r1.json")
SCHEMA = "hapa.language.editorial-pilot.v1"
WEIGHTS = dict(zip(
    ("application", "misunderstanding", "information_loss", "cultural_context",
     "transfer", "supported_language_reuse", "assessment", "translation",
     "readiness", "cost"), (15, 15, 15, 15, 10, 10, 10, 0, 5, 5)))
FIELDS = frozenset("schema_version draft_id revision code title kind languages direction scope minutes status accepted_for_teaching publication_status hypercore_key author created_on parent_card_id parent_relation hook takeaway claims lesson assessment translation_preview rank counterevidence gaps review_questions sources history".split())


def _require(condition, message):
    if not condition:
        raise ValueError("review_edition: " + message)


def _texts(value):
    return isinstance(value, list) and bool(value) and all(isinstance(x, str) and x.strip() for x in value)


def validate_pilot(pilot):
    """Reject false authority, dangling evidence, bad URLs and invalid scores."""
    _require(isinstance(pilot, dict) and set(pilot) == FIELDS, "closed pilot fields")
    _require(pilot["schema_version"] == SCHEMA, "schema")
    _require(pilot["status"] == "editorial_draft_not_forged"
             and pilot["accepted_for_teaching"] is False
             and pilot["publication_status"] == "not_published"
             and pilot["hypercore_key"] is None, "draft authority only")
    _require(isinstance(pilot["draft_id"], str) and re.fullmatch(r"hapa-language:editorial-pilot:[a-z-]+", pilot["draft_id"]), "draft identity")
    _require(type(pilot["revision"]) is int and pilot["revision"] > 0, "revision")
    _require(pilot["kind"] in {"false_friend", "expression_contrast"}, "kind")
    _require(_texts(pilot["languages"]) and len(set(pilot["languages"])) >= 2, "languages")
    for key in ("code", "title", "scope", "direction", "hook", "takeaway", "author", "created_on", "parent_relation"):
        _require(isinstance(pilot[key], str) and bool(pilot[key].strip()), key)
    _require(type(pilot["minutes"]) is int and 1 <= pilot["minutes"] <= 10, "lesson duration")
    for key in ("counterevidence", "gaps", "review_questions"):
        _require(_texts(pilot[key]), key)
    sources = pilot["sources"]
    _require(isinstance(sources, list) and bool(sources), "sources")
    ids = set()
    for source in sources:
        _require(isinstance(source, dict) and set(source) == {"id", "title", "url", "publisher", "role", "accessed_on", "rights", "snapshot_sha256"}, "source fields")
        _require(all(isinstance(source[k], str) and source[k].strip() for k in source if k != "snapshot_sha256"), "source text")
        url = urlsplit(source["url"])
        _require(url.scheme == "https" and bool(url.hostname) and not url.username and not url.password, "source URL")
        _require(source["snapshot_sha256"] is None, "this edition has no source byte custody")
        _require(source["id"] not in ids, "duplicate source")
        ids.add(source["id"])
    claim_ids = set()
    for collection, fields in (("claims", {"id", "text", "source_ids", "status"}), ("lesson", {"stage", "prompt", "reveal", "source_ids"})):
        _require(isinstance(pilot[collection], list) and bool(pilot[collection]), collection)
        for row in pilot[collection]:
            _require(isinstance(row, dict) and set(row) == fields, collection + " fields")
            _require(all(isinstance(row[k], str) and row[k].strip() for k in fields - {"source_ids"}), collection + " text")
            _require(_texts(row["source_ids"]) and set(row["source_ids"]) <= ids, "evidence reference")
            if collection == "claims":
                _require(row["id"] not in claim_ids, "duplicate claim")
                claim_ids.add(row["id"])
                _require(row["status"] in {"source_supported_paraphrase", "editorial_caution_pending_review", "editorial_hypothesis_pending_review", "bounded_evidence_limit"}, "claim authority")
    assessment = pilot["assessment"]
    _require(isinstance(assessment, dict) and set(assessment) == {"target_language", "rubric", "delayed_prompt", "measurement_status"}, "assessment fields")
    _require(assessment["target_language"] in pilot["languages"] and _texts(assessment["rubric"]), "assessment scope")
    _require(all(isinstance(assessment[k], str) and assessment[k].strip() for k in ("delayed_prompt", "measurement_status")), "assessment text")
    preview = pilot["translation_preview"]
    _require(isinstance(preview, dict) and set(preview) == {"status", "input", "unsafe_literal", "proposed", "abstain_when"}, "translation fields")
    _require(preview["status"] == "illustrative_not_integrated" and all(isinstance(v, str) and v.strip() for v in preview.values()), "translation boundary")
    rank = pilot["rank"]
    _require(isinstance(rank, dict) and set(rank) == {"scale", "factors", "reason"}, "rank fields")
    _require(isinstance(rank["factors"], dict) and set(rank["factors"]) == set(WEIGHTS), "rank factors")
    _require(all(v is None or (type(v) is int and 0 <= v <= 4) for v in rank["factors"].values()), "rank range")
    _require(isinstance(pilot["history"], list) and bool(pilot["history"]), "draft history")
    for event in pilot["history"]:
        _require(isinstance(event, dict) and set(event) == {"event_id", "on", "action", "actor", "note"}, "history fields")
        _require(event["action"] == "editorial_draft_authored" and all(isinstance(v, str) and v.strip() for v in event.values()), "history authority")
    return pilot


def priority_interval(factors):
    """Unknowns contribute a range, not a made-up midpoint or renormalization."""
    low = high = 0.0
    for key, weight in WEIGHTS.items():
        value = factors[key]
        if value is None:
            high += weight
        else:
            contribution = weight * (4 - value if key == "cost" else value) / 4
            low += contribution
            high += contribution
    return {"minimum": low, "maximum": high, "scale": 100,
            "policy": "proposed_teaching_weights_v1", "eligible_for_teaching": False}


def load_review_edition(data_root: Path):
    directory = data_root / "review-edition"
    _require(not directory.is_symlink(), "unsafe directory")
    cards = []
    for name in FILES:
        path = directory / name
        _require(not path.is_symlink() and path.is_file() and path.stat().st_size <= 65536, "unavailable pilot")
        raw = path.read_bytes()
        pilot = validate_pilot(json.loads(raw.decode("utf-8")))
        pilot["revision_sha256"] = hashlib.sha256(raw).hexdigest()
        pilot["priority_interval"] = priority_interval(pilot["rank"]["factors"])
        cards.append(pilot)
    _require(len({c["draft_id"] for c in cards}) == len(cards), "duplicate draft identity")
    return {"ok": True, "schema_version": "hapa.language.review-edition.v1",
            "edition": "first-pilots-r1", "count": len(cards),
            "truth_state": "editorial_drafts_not_forged_or_accepted",
            "coverage": {"reviewable_drafts": len(cards), "target_reviewed_cards": 12,
                         "independently_reviewed_cards": 0, "languages": ["en", "it", "ja"],
                         "not_yet_covered": ["zh", "vi", "ko"], "sound_led_validated": 0},
            "cards": cards}
