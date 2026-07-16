import copy
import hashlib
import json
import unittest
from collections import Counter

from hapa_language.opportunity_evaluation import (
    BENCHMARK_SCHEMA,
    BENCHMARK_PROTOCOL_SCHEMA,
    CALIBRATION_SCHEMA,
    HELD_OUT_CALIBRATION_SCHEMA,
    RANKING_SCHEMA,
    TRIAGE_SCHEMA,
    OpportunityEvaluationError,
    apply_pair_calibration,
    apply_pair_domain_calibration,
    benchmark_classifier,
    benchmark_protocol,
    calibrate_confidence,
    evaluate_held_out_confidence,
    rank_opportunities,
    score_opportunity,
    triage_ranking,
    validate_ranking_receipt,
    value_policy,
)
from hapa_language.opportunity_taxonomy import DIRECTED_LANGUAGE_PAIRS


def components(**updates):
    value = {
        "functional_leverage": 8000,
        "compositional_leverage": 7000,
        "conceptual_divergence": 6000,
        "information_loss": 6500,
        "learner_confusion": 6500,
        "cultural_explanatory_value": 5500,
        "emotional_value": 5500,
        "cross_pair_reuse": 5000,
        "usage_dispersion": 7000,
        "domain_breadth": 6000,
        "evidence_quality": 7500,
        "novelty": 4500,
        "learner_relevance": 6000,
        "card_readiness": 4000,
        "register_currency": 5000,
        "uncertainty": 2500,
        "review_cost": 3000,
    }
    value.update(updates)
    return value


def score_input(
    identifier="opportunity:en-it:1",
    source="en",
    target="it",
    domain="general",
    **updates
):
    component_values = components()
    value = {
        "opportunity_id": identifier,
        "source_language": source,
        "target_language": target,
        "domain": domain,
        "truth_status": "mapping_gap_candidate",
        "review_status": "bilingual_review_required",
        "calibration_status": "pair_uncalibrated",
        "scientific_confidence_basis_points": 6200,
        "components": component_values,
        "component_evidence_ids": {
            name: ["evidence:value:%s" % name] for name in component_values
        },
        "evidence_obligations": ["obligation:bilingual-review"],
        "blocking_counterevidence": False,
        "hard_gates": {
            "provenance_verified": True,
            "rights_cleared": True,
            "integrity_verified": True,
            "resource_complete": True,
            "duplicate_of": None,
            "superseded_by": None,
        },
    }
    value.update(updates)
    return value


class ValuePolicyTests(unittest.TestCase):
    def test_policy_is_closed_integer_only_and_separates_confidence(self):
        policy = value_policy()
        self.assertEqual(sum(policy["positive_component_weights"].values()), 10000)
        self.assertEqual(sum(policy["penalty_component_weights"].values()), 10000)
        self.assertFalse(policy["scientific_confidence_is_value_component"])
        self.assertFalse(policy["claim_boundary"]["automatic_card_creation"])
        self.assertEqual(len(policy["policy_sha256"]), 64)
        self.assertEqual(policy, value_policy())

    def test_score_is_integer_deterministic_and_confidence_independent(self):
        low = score_opportunity(score_input(scientific_confidence_basis_points=1000))
        high = score_opportunity(score_input(scientific_confidence_basis_points=9500))
        self.assertEqual(low["total_basis_points"], high["total_basis_points"])
        self.assertNotEqual(low["score_sha256"], high["score_sha256"])
        self.assertFalse(low["scientific_confidence_is_value_component"])
        self.assertGreater(low["positive_basis_points"], low["total_basis_points"])
        self.assertTrue(low["candidate_only"])
        self.assertFalse(low["accepted_for_teaching"])

    def test_penalties_lower_value_and_resource_gap_never_ranks(self):
        base = score_opportunity(score_input())
        costly_input = score_input()
        costly_input["components"] = components(uncertainty=10000, review_cost=10000)
        costly_input["component_evidence_ids"] = {
            name: ["evidence:value:%s" % name] for name in costly_input["components"]
        }
        costly = score_opportunity(costly_input)
        self.assertLess(costly["total_basis_points"], base["total_basis_points"])
        resource = score_opportunity(
            score_input(
                truth_status="resource_gap",
                review_status="evidence_pending",
                evidence_obligations=["repair:missing-source"],
            )
        )
        self.assertFalse(resource["rank_eligible"])
        self.assertEqual(resource["total_basis_points"], 0)
        self.assertEqual(resource["route"], "data_repair")

    def test_score_rejects_float_missing_unknown_and_out_of_range_values(self):
        cases = []
        floating = score_input()
        floating["components"]["novelty"] = 1.5
        cases.append(floating)
        missing = score_input()
        del missing["components"]["novelty"]
        cases.append(missing)
        unknown = score_input()
        unknown["unexpected"] = True
        cases.append(unknown)
        range_error = score_input()
        range_error["scientific_confidence_basis_points"] = 10001
        cases.append(range_error)
        for value in cases:
            with self.subTest(value=value):
                with self.assertRaises(OpportunityEvaluationError):
                    score_opportunity(value)

    def test_nonzero_components_require_evidence_and_hard_gates_are_explicit(self):
        missing = score_input()
        missing["component_evidence_ids"]["information_loss"] = []
        with self.assertRaisesRegex(OpportunityEvaluationError, "component_evidence"):
            score_opportunity(missing)
        gated = score_input()
        gated["hard_gates"]["rights_cleared"] = False
        score = score_opportunity(gated)
        self.assertFalse(score["rank_eligible"])
        self.assertIn("rights_not_cleared", score["exclusion_reason_codes"])
        self.assertEqual(score["route"], "hard_gate_review")


class RankingTests(unittest.TestCase):
    def test_ranking_normalizes_pair_and_domain_with_stable_ties(self):
        scores = []
        for index, (source, target) in enumerate(DIRECTED_LANGUAGE_PAIRS):
            item = score_input(
                identifier="opportunity:%s-%s:%02d" % (source, target, index),
                source=source,
                target=target,
                domain=("home", "work", "care")[index % 3],
            )
            item["components"] = components(
                functional_leverage=9000 - index * 100,
                uncertainty=1000 + index * 50,
            )
            scores.append(score_opportunity(item))
        ranking = rank_opportunities(list(reversed(scores)), limit=12)
        replay = rank_opportunities(scores, limit=12)
        self.assertEqual(ranking["schema_version"], RANKING_SCHEMA)
        self.assertEqual(ranking["projection_sha256"], replay["projection_sha256"])
        self.assertEqual(ranking["rows"], replay["rows"])
        self.assertEqual([row["rank_position"] for row in ranking["rows"]], list(range(1, 13)))
        sources = Counter(row["source_language"] for row in ranking["rows"])
        targets = Counter(row["target_language"] for row in ranking["rows"])
        pairs = Counter((row["source_language"], row["target_language"]) for row in ranking["rows"])
        domains = Counter(row["domain"] for row in ranking["rows"])
        self.assertLessEqual(max(sources.values()), ranking["caps"]["source_language"])
        self.assertLessEqual(max(targets.values()), ranking["caps"]["target_language"])
        self.assertLessEqual(max(pairs.values()), ranking["caps"]["pair"])
        self.assertLessEqual(max(domains.values()), ranking["caps"]["domain"])
        self.assertEqual(ranking["maximum_relaxation_level"], 0)
        self.assertTrue(all("pareto_frontier" in row for row in ranking["rows"]))
        self.assertTrue(all("sensitivity_margin_to_next_basis_points" in row for row in ranking["rows"]))
        self.assertEqual(validate_ranking_receipt(ranking), ranking)

    def test_ranking_excludes_resource_gaps_and_detects_tamper_and_duplicates(self):
        good = score_opportunity(score_input())
        resource = score_opportunity(
            score_input(
                identifier="opportunity:resource",
                truth_status="resource_gap",
                review_status="evidence_pending",
            )
        )
        ranked = rank_opportunities([resource, good], limit=10)
        self.assertEqual(ranked["eligible_count"], 1)
        self.assertEqual(ranked["rows"][0]["opportunity_id"], good["opportunity_id"])
        tampered = copy.deepcopy(good)
        tampered["total_basis_points"] += 1
        with self.assertRaises(OpportunityEvaluationError):
            rank_opportunities([tampered])
        forged = copy.deepcopy(tampered)
        basis = dict(forged)
        basis.pop("score_sha256")
        forged["score_sha256"] = hashlib.sha256(
            json.dumps(
                basis,
                allow_nan=False,
                ensure_ascii=False,
                separators=(",", ":"),
                sort_keys=True,
            ).encode("utf-8")
        ).hexdigest()
        with self.assertRaises(OpportunityEvaluationError):
            rank_opportunities([forged])
        with self.assertRaises(OpportunityEvaluationError):
            rank_opportunities([good, good])
        rehashed = rank_opportunities([good])
        rehashed["rows"][0]["rank_position"] = 99
        basis = dict(rehashed)
        basis.pop("projection_sha256")
        rehashed["projection_sha256"] = hashlib.sha256(
            json.dumps(
                basis,
                allow_nan=False,
                ensure_ascii=False,
                separators=(",", ":"),
                sort_keys=True,
            ).encode("utf-8")
        ).hexdigest()
        with self.assertRaisesRegex(OpportunityEvaluationError, "ranking_rederivation"):
            validate_ranking_receipt(rehashed)

    def test_quota_relaxation_is_explicit_when_one_group_is_all_that_exists(self):
        scores = []
        for index in range(8):
            scores.append(
                score_opportunity(
                    score_input(
                        identifier="opportunity:one-pair:%d" % index,
                        domain="single-domain",
                    )
                )
            )
        ranked = rank_opportunities(scores, limit=8)
        self.assertEqual(ranked["selected_count"], 8)
        self.assertGreater(ranked["maximum_relaxation_level"], 0)
        self.assertTrue(any(row["quota_relaxation_level"] > 0 for row in ranked["rows"]))


class BenchmarkAndCalibrationTests(unittest.TestCase):
    @staticmethod
    def benchmark_item(index, *, predicted="exact_lexeme", actual="exact_lexeme", blinded=True, reviewers=None):
        return {
            "item_id": "benchmark:%03d" % index,
            "source_language": "en",
            "target_language": "it",
            "predicted_realization": predicted,
            "adjudicated_realization": actual,
            "reviewer_ids": list(reviewers or ["reviewer:a", "reviewer:b"]),
            "blinded": blinded,
            "evidence_ids": ["evidence:%03d" % index],
        }

    def test_benchmark_requires_blinded_two_reviewer_examples(self):
        rows = [self.benchmark_item(index) for index in range(20)]
        rows.append(self.benchmark_item(20, blinded=False))
        rows.append(self.benchmark_item(21, reviewers=["reviewer:a"]))
        report = benchmark_classifier(rows)
        self.assertEqual(report["schema_version"], BENCHMARK_SCHEMA)
        self.assertEqual(report["accepted_count"], 20)
        self.assertEqual(report["accuracy_basis_points"], 10000)
        self.assertEqual(report["pair_status"]["en>it"], "benchmark_sufficient")
        self.assertEqual(report["pair_status"]["it>en"], "benchmark_insufficient")
        self.assertEqual(report["rejected"]["not_blinded"], 1)
        self.assertEqual(report["rejected"]["fewer_than_two_independent_reviewers"], 1)

    @staticmethod
    def protocol_item(index, *, status="human_adjudicated_gold", control="exact_translation"):
        return {
            "item_id": "protocol:%03d" % index,
            "source_language": "en",
            "target_language": "it",
            "domain": "home",
            "control_class": control,
            "sample_status": status,
            "predicted_realization": "exact_lexeme",
            "reviewer_judgments": [
                {"reviewer_id": "reviewer:a", "realization": "exact_lexeme"},
                {"reviewer_id": "reviewer:b", "realization": "exact_lexeme"},
            ],
            "adjudicated_realization": "exact_lexeme",
            "adjudicator_id": "adjudicator:c",
            "blinded": True,
            "system_scores_visible": False,
            "sense_definition": "fixture sense definition",
            "source_context": "fixture source context",
            "target_context": "fixture target context",
            "evidence_ids": ["evidence:protocol:%03d" % index],
        }

    def test_protocol_separates_human_gold_from_pending_and_synthetic_fixtures(self):
        rows = [self.protocol_item(index) for index in range(20)]
        rows.append(self.protocol_item(20, status="synthetic_fixture", control="known_uncertainty"))
        rows.append(self.protocol_item(21, status="human_review_pending", control="resource_gap"))
        report = benchmark_protocol(list(reversed(rows)))
        replay = benchmark_protocol(rows)
        self.assertEqual(report["schema_version"], BENCHMARK_PROTOCOL_SCHEMA)
        self.assertEqual(report["gold_count"], 20)
        self.assertEqual(report["classifier_report"]["accepted_count"], 20)
        self.assertEqual(report["sample_status_counts"]["synthetic_fixture"], 1)
        self.assertEqual(report["sample_status_counts"]["human_review_pending"], 1)
        self.assertEqual(report["status"], "human_evidence_incomplete")
        self.assertFalse(report["automatic_promotion_allowed"])
        self.assertEqual(report["report_sha256"], replay["report_sha256"])
        exposed = self.protocol_item(30)
        exposed["system_scores_visible"] = True
        with self.assertRaisesRegex(OpportunityEvaluationError, "scores must be hidden"):
            benchmark_protocol([exposed])
        dependent = self.protocol_item(31)
        dependent["adjudicator_id"] = "reviewer:a"
        with self.assertRaisesRegex(OpportunityEvaluationError, "independent"):
            benchmark_protocol([dependent])

    @staticmethod
    def calibration_item(index, *, source="en", target="it", correct=True, raw=7000):
        return {
            "item_id": "calibration:%s:%s:%03d" % (source, target, index),
            "source_language": source,
            "target_language": target,
            "raw_confidence_basis_points": raw,
            "correct": correct,
            "reviewer_ids": ["reviewer:a", "reviewer:b"],
            "blinded": True,
        }

    def test_calibration_is_pair_specific_monotonic_and_never_auto_promotes(self):
        rows = [
            self.calibration_item(
                index,
                correct=(index % 4 != 0),
                raw=(index % 10) * 1000 + 500,
            )
            for index in range(50)
        ]
        report = calibrate_confidence(rows)
        self.assertEqual(report["schema_version"], CALIBRATION_SCHEMA)
        self.assertEqual(report["pair_reports"]["en>it"]["status"], "pair_calibrated")
        self.assertEqual(report["pair_reports"]["it>en"]["status"], "pair_uncalibrated")
        mapping = report["pair_reports"]["en>it"]["monotonic_calibrator"]
        values = [row["calibrated_basis_points"] for row in mapping]
        self.assertEqual(len(values), 10)
        self.assertEqual(values, sorted(values))
        applied = apply_pair_calibration(report, "en", "it", 7200)
        self.assertEqual(applied["status"], "pair_calibrated")
        self.assertTrue(applied["review_required"])
        self.assertFalse(applied["automatic_promotion_allowed"])
        reverse = apply_pair_calibration(report, "it", "en", 7200)
        self.assertEqual(reverse["status"], "pair_uncalibrated")
        self.assertEqual(reverse["calibrated_basis_points"], 7200)

    def test_calibration_requires_both_outcomes_and_minimum_sample(self):
        all_correct = [self.calibration_item(index) for index in range(60)]
        report = calibrate_confidence(all_correct)
        self.assertEqual(report["pair_reports"]["en>it"]["status"], "pair_uncalibrated")
        too_few = [
            self.calibration_item(index, correct=index % 2 == 0) for index in range(49)
        ]
        report = calibrate_confidence(too_few)
        self.assertEqual(report["pair_reports"]["en>it"]["status"], "pair_uncalibrated")

    def test_sparse_calibrated_pair_maps_previously_empty_confidence_bins(self):
        rows = [
            self.calibration_item(
                index,
                correct=index % 3 != 0,
                raw=500 if index < 25 else 9500,
            )
            for index in range(50)
        ]
        report = calibrate_confidence(rows)
        mapping = report["pair_reports"]["en>it"]["monotonic_calibrator"]
        self.assertEqual({row["bin"] for row in mapping}, set(range(10)))
        middle = apply_pair_calibration(report, "en", "it", 5500)
        self.assertEqual(middle["status"], "pair_calibrated")
        self.assertGreaterEqual(middle["calibrated_basis_points"], 0)
        self.assertLessEqual(middle["calibrated_basis_points"], 10000)

    @staticmethod
    def held_out_item(index):
        correct = index < 25
        return {
            "item_id": "held-out:%03d" % index,
            "source_language": "en",
            "target_language": "it",
            "domain": "home",
            "split": "held_out",
            "method_confidence_basis_points": 9000 if correct else 1000,
            "missing_edge_baseline_basis_points": 5000,
            "token_length_baseline_basis_points": 4500 + (index % 2) * 1000,
            "correct": correct,
            "reviewer_ids": ["reviewer:a", "reviewer:b"],
            "blinded": True,
            "label_status": "human_adjudicated_gold",
            "snapshot_ids": ["snapshot:wikidict:v1", "snapshot:usage:v1"],
            "label_set_version": "gold-labels-v1",
            "method_version": "gap-method-v1",
        }

    def test_held_out_pair_domain_report_compares_baselines_and_fails_closed(self):
        rows = [self.held_out_item(index) for index in range(50)]
        report = evaluate_held_out_confidence(list(reversed(rows)), top_k=10)
        replay = evaluate_held_out_confidence(rows, top_k=10)
        self.assertEqual(report["schema_version"], HELD_OUT_CALIBRATION_SCHEMA)
        self.assertEqual(report["report_sha256"], replay["report_sha256"])
        pair_domain = report["pair_domain_reports"]["en>it|home"]
        self.assertEqual(pair_domain["status"], "pair_domain_calibrated")
        self.assertEqual(pair_domain["method"]["precision_at_k_basis_points"], 10000)
        self.assertGreater(pair_domain["method"]["pr_auc_basis_points"], 9000)
        self.assertIn("missing_edge", pair_domain["baselines"])
        self.assertTrue(all(isinstance(value, int) for value in pair_domain["method"]["precision_at_k_95_interval_basis_points"]))
        applied = apply_pair_domain_calibration(report, "en", "it", "home", 9000)
        self.assertEqual(applied["status"], "pair_domain_calibrated")
        self.assertTrue(applied["review_required"])
        reverse = apply_pair_domain_calibration(report, "it", "en", "home", 9000)
        self.assertEqual(reverse["status"], "pair_domain_uncalibrated")
        self.assertEqual(reverse["calibrated_basis_points"], 9000)


class TriageTests(unittest.TestCase):
    def test_triage_routes_evidence_calibration_review_and_card_ready_states(self):
        cases = [
            score_input(identifier="opportunity:evidence"),
            score_input(
                identifier="opportunity:calibration",
                evidence_obligations=[],
            ),
            score_input(
                identifier="opportunity:review",
                evidence_obligations=[],
                calibration_status="pair_calibrated",
            ),
            score_input(
                identifier="opportunity:ready",
                truth_status="reviewed_expression_opportunity",
                review_status="bilingual_reviewed_candidate",
                evidence_obligations=[],
                calibration_status="pair_calibrated",
            ),
            score_input(
                identifier="opportunity:blocking",
                evidence_obligations=[],
                calibration_status="pair_calibrated",
                blocking_counterevidence=True,
            ),
        ]
        scores = [score_opportunity(value) for value in cases]
        projection = triage_ranking(rank_opportunities(scores, limit=10))
        self.assertEqual(projection["schema_version"], TRIAGE_SCHEMA)
        by_id = {row["opportunity_id"]: row for row in projection["rows"]}
        self.assertEqual(by_id["opportunity:evidence"]["triage_status"], "evidence_pending")
        self.assertEqual(by_id["opportunity:calibration"]["triage_status"], "calibration_pending")
        self.assertEqual(by_id["opportunity:review"]["triage_status"], "bilingual_review_required")
        self.assertEqual(by_id["opportunity:ready"]["triage_status"], "card_candidate_ready")
        self.assertEqual(by_id["opportunity:blocking"]["triage_status"], "adjudication_required")
        self.assertTrue(projection["append_only_decision_required"])
        self.assertFalse(projection["automatic_card_creation"])
        self.assertFalse(projection["accepted_for_teaching"])

    def test_triage_rejects_rehashed_or_mutated_ranking(self):
        ranking = rank_opportunities([score_opportunity(score_input())])
        ranking["rows"][0]["rank_position"] = 99
        with self.assertRaises(OpportunityEvaluationError):
            triage_ranking(ranking)


if __name__ == "__main__":
    unittest.main()
