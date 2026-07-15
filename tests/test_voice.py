import json
import math
import unittest
from pathlib import Path

from hapa_language.contracts import ContractError
from hapa_language.domain.learning import LEARNER_EVENT_SCHEMA, validate_learner_event
from hapa_language.voice import (
    PRONUNCIATION_ROW_FIELDS,
    build_pronunciation_evidence,
    canonical_pronunciation_receipt,
    validate_pronunciation_evidence,
)


ROOT = Path(__file__).resolve().parents[1]


class PronunciationEvidenceTests(unittest.TestCase):
    def test_builder_is_deterministic_and_keeps_confidence_separate(self):
        first = build_pronunciation_evidence(
            "with_support", confidence=0.75, evidence_strength=0.5
        )
        replay = build_pronunciation_evidence(
            "with_support", confidence=0.75, evidence_strength=0.5
        )
        less_confident = build_pronunciation_evidence(
            "with_support", confidence=0.25, evidence_strength=0.5
        )
        self.assertEqual(first, replay)
        self.assertEqual(first["value"], 0.5)
        self.assertEqual(first["uncertainty"], 0.25)
        self.assertEqual(less_confident["value"], first["value"])
        self.assertEqual(less_confident["evidence_strength"], first["evidence_strength"])
        self.assertEqual(less_confident["uncertainty"], 0.75)
        self.assertEqual(first["evidence_source"], "self_report")
        self.assertFalse(first["mastery_claimed"])

    def test_not_yet_is_observed_but_omitted_is_canonical_unobserved(self):
        not_yet = build_pronunciation_evidence(
            "not_yet", confidence=0.0, evidence_strength=0.25
        )
        omitted = build_pronunciation_evidence("omitted")
        self.assertTrue(not_yet["observed"])
        self.assertEqual(not_yet["value"], 0.0)
        self.assertGreater(not_yet["evidence_strength"], 0)
        self.assertEqual(
            omitted,
            {
                "value": None,
                "evidence_strength": 0.0,
                "evidence_source": "unobserved",
                "uncertainty": 1.0,
                "source_stage": "attempt",
                "observed": False,
                "mastery_claimed": False,
            },
        )

    def test_receipt_is_canonical_and_contains_only_the_exact_coded_row(self):
        row = build_pronunciation_evidence(
            "independent", confidence=0.5, evidence_strength=0.25
        )
        receipt = canonical_pronunciation_receipt(dict(reversed(list(row.items()))))
        self.assertEqual(receipt, canonical_pronunciation_receipt(row))
        self.assertEqual(set(json.loads(receipt)), set(PRONUNCIATION_ROW_FIELDS))
        for forbidden in (
            "blob", "audio", "transcript", "device", "permission", "language", "duration"
        ):
            self.assertNotIn(forbidden, receipt.lower())

    def test_validator_rejects_raw_fields_spoofed_sources_and_invalid_numbers(self):
        valid = build_pronunciation_evidence(
            "with_support", confidence=0.5, evidence_strength=0.25
        )
        probes = [
            {**valid, "raw_audio": "bytes"},
            {**valid, "evidence_source": "direct_observation"},
            {**valid, "mastery_claimed": True},
            {**valid, "value": float("nan")},
            {**valid, "evidence_strength": 0},
            {**valid, "uncertainty": math.inf},
            {**valid, "observed": 1},
        ]
        for probe in probes:
            with self.subTest(probe=probe):
                with self.assertRaises(ContractError):
                    validate_pronunciation_evidence(probe)

    def test_schema_is_exact_and_matches_the_practice_v2_optional_row(self):
        schema = json.loads(
            (ROOT / "schemas" / "pronunciation-evidence.schema.json").read_text(
                encoding="utf-8"
            )
        )
        self.assertEqual(
            schema["$schema"], "https://json-schema.org/draft/2020-12/schema"
        )
        self.assertFalse(schema["additionalProperties"])
        self.assertEqual(set(schema["required"]), set(PRONUNCIATION_ROW_FIELDS))
        self.assertEqual(set(schema["properties"]), set(PRONUNCIATION_ROW_FIELDS))
        self.assertEqual(schema["x-hapa-boundaries"]["transcription"], "none")
        self.assertEqual(schema["x-hapa-boundaries"]["speech_scoring"], "none")
        self.assertFalse(schema["x-hapa-boundaries"]["cloud_processing"])

        pronunciation = build_pronunciation_evidence(
            "with_support", confidence=0.75, evidence_strength=0.25
        )
        unobserved = {
            "value": None,
            "evidence_strength": 0,
            "evidence_source": "unobserved",
            "uncertainty": 1,
            "source_stage": "attempt",
            "observed": False,
            "mastery_claimed": False,
        }
        event = {
            "schema_version": LEARNER_EVENT_SCHEMA,
            "event_id": "practice:voice-test",
            "learner_id": "learner:voice-test",
            "card_id": "hapa://hapa.language/card/voice-test",
            "lesson_id": None,
            "lesson_version": "1.0.0",
            "stage": "attempt",
            "observed_at": "2026-07-15T00:00:00Z",
            "attempt": {
                "cue_id": "voice.attempt",
                "response_mode": "spoken",
                "response_present": True,
                "intervention": {"kind": "none", "applied": False},
                "outcome": "partial",
            },
            "feedback": {"codes": [], "form_errors": [], "concept_errors": []},
            "mastery": {
                "recognition": dict(unobserved),
                "production": dict(unobserved),
                "conceptual_interpretation": dict(unobserved),
                "confidence": dict(unobserved),
                "pronunciation": pronunciation,
            },
            "private_evidence": {},
            "consent": {
                "contribution": {
                    "allowed": False, "scope": [], "recorded_at": None, "revoked_at": None
                },
                "aggregate_research": {
                    "allowed": False, "scope": [], "recorded_at": None, "revoked_at": None
                },
            },
            "retention": {
                "policy": "local_until_deleted",
                "delete_after": None,
                "withdrawal_state": "active",
            },
            "privacy_class": "private_learner",
            "export_class": "never",
            "extensions": {},
        }
        normalized = validate_learner_event(event)
        self.assertEqual(normalized["mastery"]["pronunciation"], pronunciation)


if __name__ == "__main__":
    unittest.main()
