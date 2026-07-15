import copy
import json
import unittest
from pathlib import Path

from hapa_language.contracts import ContractError
from hapa_language.domain.multimodal import TIER_KINDS, validate_multimodal_timeline


ROOT = Path(__file__).resolve().parents[1]
PRODUCTION = ROOT / "data" / "multimodal" / "c08.json"
SYNTHETIC = ROOT / "tests" / "fixtures" / "c08-synthetic-multimodal-timeline.json"
SCHEMA = ROOT / "schemas" / "multimodal-timeline.schema.json"


def load(path):
    return json.loads(path.read_text(encoding="utf-8"))


class MultimodalTimelineTests(unittest.TestCase):
    def test_production_c08_is_a_strict_unavailable_annotation_skeleton(self):
        timeline = validate_multimodal_timeline(load(PRODUCTION))
        self.assertEqual(timeline["candidate_code"], "C08")
        self.assertEqual(timeline["record_kind"], "production_candidate")
        self.assertEqual(timeline["truth_state"], "candidate_media_unavailable")
        self.assertIsNone(timeline["duration_ms"])
        self.assertFalse(timeline["raw_media"]["playable"])
        self.assertIsNone(timeline["raw_media"]["artifact_id"])
        self.assertIsNone(timeline["raw_media"]["license_id"])
        self.assertEqual(timeline["captions"], {"status": "unavailable", "language_code": "it", "cues": []})
        self.assertEqual([tier["kind"] for tier in timeline["annotations"]["tiers"]], list(TIER_KINDS))
        self.assertFalse(any(tier["segments"] for tier in timeline["annotations"]["tiers"]))
        self.assertEqual(timeline["derived_pose"]["availability"], "unavailable")
        self.assertEqual(timeline["claims"]["truth_state"], "candidate_text_claims_not_time_aligned")

    def test_synthetic_fixture_proves_overlap_without_becoming_evidence(self):
        timeline = validate_multimodal_timeline(load(SYNTHETIC))
        tiers = {tier["kind"]: tier for tier in timeline["annotations"]["tiers"]}
        self.assertEqual(timeline["truth_state"], "synthetic_protocol_non_evidence")
        self.assertFalse(timeline["raw_media"]["playable"])
        self.assertIsNone(timeline["raw_media"]["artifact_id"])
        self.assertLess(tiers["speech"]["segments"][0]["start_ms"], tiers["hands"]["segments"][0]["end_ms"])
        self.assertLess(tiers["hands"]["segments"][0]["start_ms"], tiers["prosody"]["segments"][0]["end_ms"])
        self.assertEqual([row["value"] for row in tiers["phase"]["segments"]], ["preparation", "stroke", "hold", "retraction"])
        self.assertEqual(tiers["function"]["segments"], [])
        self.assertEqual(tiers["interpretation"]["segments"], [])
        for tier in timeline["annotations"]["tiers"]:
            for segment in tier["segments"]:
                self.assertEqual(segment["provenance"]["kind"], "synthetic_protocol")
                self.assertEqual(segment["provenance"]["truth_state"], "non_evidence")
        self.assertTrue(all(cue["truth_state"] == "non_evidence" for cue in timeline["captions"]["cues"]))
        self.assertEqual(timeline["claims"]["claim_ids"], [])

    def test_media_annotations_pose_and_claims_are_independently_versioned(self):
        timeline = validate_multimodal_timeline(load(SYNTHETIC))
        records = [timeline["raw_media"], timeline["annotations"], timeline["derived_pose"], timeline["claims"]]
        identities = [record["identity"] for record in records]
        self.assertEqual(len({identity["global_id"] for identity in identities}), 4)
        self.assertEqual([identity["version"] for identity in identities], [
            "0.1.0-synthetic", "0.2.0-synthetic", "0.3.0-synthetic", "0.4.0-synthetic"
        ])
        self.assertEqual(timeline["annotations"]["raw_media_ref"], {
            "global_id": identities[0]["global_id"], "version": identities[0]["version"]
        })
        self.assertEqual(timeline["derived_pose"]["annotation_ref"], {
            "global_id": identities[1]["global_id"], "version": identities[1]["version"]
        })
        self.assertEqual(timeline["claims"]["annotation_ref"], {
            "global_id": identities[1]["global_id"], "version": identities[1]["version"]
        })

    def test_signed_languages_are_language_records_never_tiers(self):
        timeline = validate_multimodal_timeline(load(SYNTHETIC))
        signed = [language for language in timeline["languages"] if language["modality"] == "signed"]
        self.assertEqual(signed[0]["code"], "ase")
        self.assertNotIn("signed_language", [tier["kind"] for tier in timeline["annotations"]["tiers"]])
        invalid = load(SYNTHETIC)
        invalid["annotations"]["tiers"][2]["kind"] = "signed_language"
        invalid["annotations"]["tiers"][2]["tier_id"] = "signed_language"
        with self.assertRaisesRegex(ContractError, "signed languages are language records"):
            validate_multimodal_timeline(invalid)

    def test_contract_fails_closed_on_playback_timing_claims_and_refs(self):
        cases = []
        playable = load(SYNTHETIC)
        playable["raw_media"]["playable"] = True
        cases.append(playable)
        bad_time = load(SYNTHETIC)
        bad_time["annotations"]["tiers"][0]["segments"][0]["end_ms"] = 5000
        cases.append(bad_time)
        invented_function = load(SYNTHETIC)
        invented_function["annotations"]["tiers"][8]["segments"] = [
            copy.deepcopy(invented_function["annotations"]["tiers"][2]["segments"][0])
        ]
        invented_function["annotations"]["tiers"][8]["segments"][0]["segment_id"] = "invented-function"
        cases.append(invented_function)
        wrong_ref = load(SYNTHETIC)
        wrong_ref["claims"]["annotation_ref"]["version"] = "9.9.9"
        cases.append(wrong_ref)
        unknown = load(SYNTHETIC)
        unknown["raw_media"]["raw_transcript"] = "must fail"
        cases.append(unknown)
        bad_tier_provenance = load(SYNTHETIC)
        bad_tier_provenance["annotations"]["tiers"][0]["provenance"]["truth_state"] = "observed"
        cases.append(bad_tier_provenance)
        bad_caption_state = load(SYNTHETIC)
        bad_caption_state["captions"]["status"] = "available"
        cases.append(bad_caption_state)
        invented_license = load(PRODUCTION)
        invented_license["raw_media"]["license_id"] = "invented-license"
        cases.append(invented_license)
        bad_confidence = load(SYNTHETIC)
        bad_confidence["annotations"]["tiers"][0]["provenance"]["confidence"] = 1.5
        cases.append(bad_confidence)
        promoted_fixture = load(SYNTHETIC)
        promoted_fixture["raw_media"]["truth_state"] = "observed_media"
        cases.append(promoted_fixture)
        extracted_fixture_pose = load(SYNTHETIC)
        extracted_fixture_pose["derived_pose"]["availability"] = "available"
        cases.append(extracted_fixture_pose)
        promoted_production_claim = load(PRODUCTION)
        promoted_production_claim["claims"]["provenance"]["truth_state"] = "accepted_for_teaching"
        cases.append(promoted_production_claim)
        for case in cases:
            with self.subTest(case=cases.index(case)):
                with self.assertRaises(ContractError):
                    validate_multimodal_timeline(case)

    def test_schema_declares_strict_truth_and_type_boundaries(self):
        schema = load(SCHEMA)
        rendered = json.dumps(schema, sort_keys=True)
        self.assertFalse(schema["additionalProperties"])
        self.assertIn("synthetic_protocol_non_evidence", rendered)
        self.assertIn("candidate_media_unavailable", rendered)
        self.assertIn("signed_languages", schema["x-hapa-boundaries"])
        self.assertNotIn('"signed_language"', rendered)
        self.assertEqual(schema["x-hapa-boundaries"]["raw_media_annotations_pose_claims"], "independently_versioned")


if __name__ == "__main__":
    unittest.main()
