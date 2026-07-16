import copy
import json
import unittest
from pathlib import Path

from hapa_language.contracts import ContractError
from hapa_language.data_contracts import (
    OPPORTUNITY_REVIEW_STATES as DATA_CONTRACT_REVIEW_STATES,
    OPPORTUNITY_TRUTH_STATES as DATA_CONTRACT_TRUTH_STATES,
    TARGET_REALIZATIONS as DATA_CONTRACT_TARGET_REALIZATIONS,
)
from hapa_language.opportunity_taxonomy import (
    DIRECTED_LANGUAGE_PAIRS,
    EVIDENCE_KINDS,
    LIFECYCLE_STAGES,
    REVISION_SCHEMA_VERSION,
    REVIEW_STATES,
    SUPPORTED_LANGUAGES,
    TARGET_REALIZATIONS,
    TRUTH_STATES,
    direction_identity_examples,
    make_opportunity_id,
    opportunity_revision_digest,
    taxonomy_fixture,
    validate_opportunity_history,
    validate_opportunity_revision,
)


def _sense(language="en"):
    return {
        "lexical_sense_id": "fixture:sense:%s:001" % language,
        "version": "fixture-v1",
        "language": language,
        "part_of_speech": "fixture-pos",
    }


FIXTURE_SCOPE_ID = "fixture:scope:general"


def _fact(
    evidence_id,
    kind,
    independence_key,
    supports,
    *,
    realization=None,
    source="en",
    target="it",
):
    return {
        "evidence_id": evidence_id,
        "opportunity_id": make_opportunity_id(
            source, target, _sense(source), FIXTURE_SCOPE_ID
        ),
        "kind": kind,
        "source_id": "fixture:source:%s" % evidence_id,
        "source_revision": "fixture-revision-1",
        "independence_key": independence_key,
        "scope_id": FIXTURE_SCOPE_ID,
        "target_realization": realization,
        "supports": supports,
        "extensions": {},
    }


WIKIDICT_FACT = _fact(
    "wikidict:alignment:1",
    "interwiki_title_alignment_only",
    "fixture:wikidict",
    ["alignment_seed"],
)
LEXICAL_FACT = _fact(
    "lexical:sense-pos:1",
    "independent_lexical_sense_pos",
    "fixture:lexical-source",
    ["source_sense_identity", "target_realization"],
    realization="exact_lexeme",
)
USAGE_FACT = _fact(
    "usage:corpus:1",
    "independent_usage_corpus",
    "fixture:usage-source",
    ["usage_corroboration"],
    realization="exact_lexeme",
)
REVIEW_FACT = _fact(
    "review:bilingual:1",
    "bilingual_review",
    "fixture:review-source",
    ["review_decision", "target_realization"],
    realization="exact_lexeme",
)


def _corroboration_facts(realization, *, source="en", target="it", review=False):
    suffix = "%s:%s:%s" % (source, target, realization)
    facts = [
        _fact(
            "lexical:%s" % suffix,
            "independent_lexical_sense_pos",
            "fixture:lexical-source:%s" % source,
            ["source_sense_identity", "target_realization"],
            realization=realization,
            source=source,
            target=target,
        ),
        _fact(
            "usage:%s" % suffix,
            "independent_usage_corpus",
            "fixture:usage-source:%s" % target,
            ["usage_corroboration"],
            realization=realization,
            source=source,
            target=target,
        ),
    ]
    if review:
        facts.append(
            _fact(
                "review:%s" % suffix,
                "bilingual_review",
                "fixture:review-source:%s:%s" % (source, target),
                ["review_decision", "target_realization"],
                realization=realization,
                source=source,
                target=target,
            )
        )
    return facts


def _counter_fact(realization="exact_lexeme", *, source="en", target="it"):
    return _fact(
        "counter:%s:%s:%s" % (source, target, realization),
        "counterevidence",
        "fixture:counter-source:%s:%s" % (source, target),
        ["counterevidence"],
        realization=realization,
        source=source,
        target=target,
    )


def _revision(
    number,
    *,
    stage,
    realization,
    truth_status,
    review_status,
    facts,
    obligations,
    previous=None,
    receipts=None,
    counterevidence_dispositions=None,
    source="en",
    target="it",
):
    sense = _sense(source)
    route = {
        "seeded": "opportunity_review",
        "review": "opportunity_review",
        "candidate_drafting": "card_candidate_drafting",
        "publication": "governed_publication",
        "data_repair": "data_repair",
    }[stage]
    if truth_status == "resource_gap":
        route = "data_repair"
    return {
        "schema_version": REVISION_SCHEMA_VERSION,
        "opportunity_id": make_opportunity_id(source, target, sense, FIXTURE_SCOPE_ID),
        "decision_id": "fixture:decision:%d" % number,
        "revision": number,
        "previous_revision_digest": (
            None if previous is None else opportunity_revision_digest(previous)
        ),
        "source_language": source,
        "target_language": target,
        "source_lexical_sense": sense,
        "scope_id": FIXTURE_SCOPE_ID,
        "target_realization": realization,
        "truth_status": truth_status,
        "lifecycle_stage": stage,
        "review_status": review_status,
        "evidence_facts": copy.deepcopy(facts),
        "evidence_obligations": list(obligations),
        "counterevidence_dispositions": copy.deepcopy(
            counterevidence_dispositions or []
        ),
        "route": route,
        "card_candidate_allowed": stage in {"candidate_drafting", "publication"},
        "candidate_only": True,
        "accepted_for_teaching": False,
        "publication_side_effect": False,
        "publication_receipt_ids": list(receipts or []),
        "extensions": {},
    }


def _complete_history():
    seed = _revision(
        1,
        stage="seeded",
        realization="no_evidence",
        truth_status="mapping_gap_candidate",
        review_status="evidence_pending",
        facts=[WIKIDICT_FACT],
        obligations=["obligation:independent-lexical-and-usage-evidence"],
    )
    review = _revision(
        2,
        stage="review",
        realization="exact_lexeme",
        truth_status="reviewed_expression_opportunity",
        review_status="bilingual_reviewed_candidate",
        facts=[WIKIDICT_FACT, LEXICAL_FACT, USAGE_FACT, REVIEW_FACT],
        obligations=[],
        previous=seed,
    )
    draft = _revision(
        3,
        stage="candidate_drafting",
        realization="exact_lexeme",
        truth_status="reviewed_expression_opportunity",
        review_status="bilingual_reviewed_candidate",
        facts=[WIKIDICT_FACT, LEXICAL_FACT, USAGE_FACT, REVIEW_FACT],
        obligations=[],
        previous=review,
    )
    publication = _revision(
        4,
        stage="publication",
        realization="exact_lexeme",
        truth_status="reviewed_expression_opportunity",
        review_status="bilingual_reviewed_candidate",
        facts=[WIKIDICT_FACT, LEXICAL_FACT, USAGE_FACT, REVIEW_FACT],
        obligations=[],
        previous=draft,
        receipts=["receipt:governed-candidate-publication:1"],
    )
    return [seed, review, draft, publication]


class OpportunityTaxonomyTests(unittest.TestCase):
    def test_taxonomy_freezes_six_languages_thirty_directions_and_all_labels(self):
        self.assertEqual(SUPPORTED_LANGUAGES, ("en", "it", "ja", "zh", "vi", "ko"))
        self.assertEqual(len(DIRECTED_LANGUAGE_PAIRS), 30)
        self.assertEqual(len(set(DIRECTED_LANGUAGE_PAIRS)), 30)
        self.assertTrue(all(source != target for source, target in DIRECTED_LANGUAGE_PAIRS))
        self.assertEqual(
            set(TARGET_REALIZATIONS),
            {
                "exact_lexeme",
                "lexicalized_mwe",
                "broader",
                "narrower",
                "partial_overlap",
                "target_colexifies_senses",
                "productive_morphology_or_grammar",
                "free_paraphrase",
                "borrowing_or_transliteration",
                "culture_referential_lacuna",
                "no_evidence",
                "resource_gap",
            },
        )
        self.assertEqual(set(TARGET_REALIZATIONS), set(DATA_CONTRACT_TARGET_REALIZATIONS))
        self.assertEqual(set(TRUTH_STATES), set(DATA_CONTRACT_TRUTH_STATES))
        self.assertEqual(set(REVIEW_STATES), set(DATA_CONTRACT_REVIEW_STATES))
        schema = json.loads(
            (
                Path(__file__).resolve().parents[1]
                / "schemas"
                / "expression-opportunity.schema.json"
            ).read_text(encoding="utf-8")
        )
        self.assertEqual(
            set(TARGET_REALIZATIONS),
            set(schema["properties"]["target_realization"]["enum"]),
        )

    def test_taxonomy_fixture_is_machine_readable_and_truth_bounded(self):
        fixture = taxonomy_fixture()
        self.assertEqual(fixture["schema_version"], "hapa.language.expression-opportunity-taxonomy.v1")
        self.assertEqual(
            fixture["truth_status"],
            "synthetic_contract_fixture_not_linguistic_evidence",
        )
        self.assertEqual(len(fixture["directed_pairs"]), 30)
        self.assertEqual(
            {item["label"] for item in fixture["target_realizations"]},
            set(TARGET_REALIZATIONS),
        )
        self.assertEqual(
            fixture["lifecycle_transitions"]["seeded"],
            ["data_repair", "review", "seeded"],
        )
        self.assertEqual(
            set(fixture["wikidict_evidence_kinds"]),
            {"interwiki_title_alignment_only", "monolingual_title_membership_only"},
        )
        self.assertEqual(
            fixture["opportunity_identity_fields"],
            [
                "source_language",
                "target_language",
                "source_lexical_sense.lexical_sense_id",
                "source_lexical_sense.version",
                "source_lexical_sense.part_of_speech",
                "scope_id",
            ],
        )

    def test_thirty_direction_examples_are_sense_bound_stable_and_unique(self):
        examples = direction_identity_examples()
        self.assertEqual(len(examples), 30)
        self.assertEqual(
            {(item["source_language"], item["target_language"]) for item in examples},
            set(DIRECTED_LANGUAGE_PAIRS),
        )
        self.assertEqual(len({item["opportunity_id"] for item in examples}), 30)
        self.assertTrue(
            all(
                item["truth_status"]
                == "synthetic_identity_example_not_linguistic_evidence"
                for item in examples
            )
        )
        self.assertEqual(examples, direction_identity_examples())

    def test_identity_changes_with_direction_sense_version_and_pos(self):
        sense = _sense("en")
        base = make_opportunity_id("en", "it", sense, FIXTURE_SCOPE_ID)
        self.assertNotEqual(
            base, make_opportunity_id("en", "ja", sense, FIXTURE_SCOPE_ID)
        )
        changed_version = copy.deepcopy(sense)
        changed_version["version"] = "fixture-v2"
        self.assertNotEqual(
            base,
            make_opportunity_id("en", "it", changed_version, FIXTURE_SCOPE_ID),
        )
        changed_pos = copy.deepcopy(sense)
        changed_pos["part_of_speech"] = "different-fixture-pos"
        self.assertNotEqual(
            base, make_opportunity_id("en", "it", changed_pos, FIXTURE_SCOPE_ID)
        )
        self.assertNotEqual(
            base, make_opportunity_id("en", "it", sense, "fixture:scope:regional")
        )

    def test_complete_seed_review_draft_publication_history_validates(self):
        history = _complete_history()
        before = copy.deepcopy(history)
        normalized = validate_opportunity_history(history)
        self.assertEqual(history, before)
        self.assertIsNot(normalized, history)
        self.assertEqual(
            [revision["lifecycle_stage"] for revision in normalized],
            ["seeded", "review", "candidate_drafting", "publication"],
        )
        self.assertFalse(normalized[-1]["publication_side_effect"])
        self.assertFalse(normalized[-1]["accepted_for_teaching"])

    def test_lexical_gap_hypothesis_requires_corroborated_free_paraphrase(self):
        gap_facts = _corroboration_facts("free_paraphrase")
        value = _revision(
            1,
            stage="seeded",
            realization="free_paraphrase",
            truth_status="lexical_gap_hypothesis",
            review_status="bilingual_review_required",
            facts=gap_facts,
            obligations=[],
        )
        self.assertEqual(
            validate_opportunity_revision(value)["truth_status"],
            "lexical_gap_hypothesis",
        )

        for realization in set(TARGET_REALIZATIONS) - {"free_paraphrase"}:
            invalid = copy.deepcopy(value)
            invalid["target_realization"] = realization
            with self.subTest(realization=realization):
                with self.assertRaises(ContractError):
                    validate_opportunity_revision(invalid)

    def test_every_realization_label_has_a_valid_truth_bounded_revision(self):
        for realization in TARGET_REALIZATIONS:
            if realization == "resource_gap":
                value = _revision(
                    1,
                    stage="seeded",
                    realization=realization,
                    truth_status="resource_gap",
                    review_status="evidence_pending",
                    facts=[WIKIDICT_FACT],
                    obligations=["repair:fixture-resource"],
                )
            elif realization == "no_evidence":
                value = _revision(
                    1,
                    stage="seeded",
                    realization=realization,
                    truth_status="mapping_gap_candidate",
                    review_status="evidence_pending",
                    facts=[WIKIDICT_FACT],
                    obligations=["obligation:fixture-evidence"],
                )
            else:
                facts = _corroboration_facts(realization, review=True)
                value = _revision(
                    2,
                    stage="review",
                    realization=realization,
                    truth_status="reviewed_expression_opportunity",
                    review_status="bilingual_reviewed_candidate",
                    facts=facts,
                    obligations=[],
                )
                value["previous_revision_digest"] = "0" * 64
            with self.subTest(realization=realization):
                self.assertEqual(
                    validate_opportunity_revision(value)["target_realization"],
                    realization,
                )

    def test_lexical_gap_rejects_missing_or_non_independent_evidence(self):
        gap_facts = _corroboration_facts("free_paraphrase")
        value = _revision(
            1,
            stage="seeded",
            realization="free_paraphrase",
            truth_status="lexical_gap_hypothesis",
            review_status="bilingual_review_required",
            facts=gap_facts,
            obligations=[],
        )
        for facts in ([gap_facts[0]], [gap_facts[1]], [WIKIDICT_FACT]):
            invalid = copy.deepcopy(value)
            invalid["evidence_facts"] = copy.deepcopy(facts)
            with self.subTest(kinds=[fact["kind"] for fact in facts]):
                with self.assertRaisesRegex(ContractError, "corroboration_gate"):
                    validate_opportunity_revision(invalid)

        same_custody = copy.deepcopy(value)
        same_custody["evidence_facts"][1]["independence_key"] = same_custody[
            "evidence_facts"
        ][0]["independence_key"]
        with self.assertRaisesRegex(ContractError, "corroboration_independence"):
            validate_opportunity_revision(same_custody)

    def test_evidence_cannot_be_reused_across_opportunities_or_realizations(self):
        foreign = _revision(
            1,
            stage="seeded",
            realization="free_paraphrase",
            truth_status="lexical_gap_hypothesis",
            review_status="bilingual_review_required",
            facts=_corroboration_facts("free_paraphrase", source="en", target="it"),
            obligations=[],
            source="ja",
            target="ko",
        )
        with self.assertRaisesRegex(ContractError, "evidence_scope"):
            validate_opportunity_revision(foreign)

        wrong_realization = _revision(
            1,
            stage="seeded",
            realization="free_paraphrase",
            truth_status="lexical_gap_hypothesis",
            review_status="bilingual_review_required",
            facts=_corroboration_facts("exact_lexeme"),
            obligations=[],
        )
        with self.assertRaisesRegex(ContractError, "corroboration_gate"):
            validate_opportunity_revision(wrong_realization)

        wrong_scope = _revision(
            1,
            stage="seeded",
            realization="free_paraphrase",
            truth_status="lexical_gap_hypothesis",
            review_status="bilingual_review_required",
            facts=_corroboration_facts("free_paraphrase"),
            obligations=[],
        )
        wrong_scope["evidence_facts"][0]["scope_id"] = "fixture:scope:other"
        with self.assertRaisesRegex(ContractError, "evidence_scope"):
            validate_opportunity_revision(wrong_scope)

    def test_evidence_kind_roles_fail_closed(self):
        base = _complete_history()[0]
        cases = (
            (LEXICAL_FACT, "usage_corroboration"),
            (USAGE_FACT, "target_realization"),
            (REVIEW_FACT, "source_sense_identity"),
        )
        for fact, extra_role in cases:
            invalid_fact = copy.deepcopy(fact)
            invalid_fact["supports"].append(extra_role)
            value = copy.deepcopy(base)
            value["evidence_facts"] = [invalid_fact]
            with self.subTest(kind=fact["kind"], role=extra_role):
                with self.assertRaisesRegex(ContractError, "evidence_support"):
                    validate_opportunity_revision(value)

    def test_wikidict_facts_are_alignment_seeds_only_and_cannot_promote(self):
        invalid_fact = copy.deepcopy(WIKIDICT_FACT)
        invalid_fact["supports"] = ["source_sense_identity"]
        value = _revision(
            1,
            stage="seeded",
            realization="no_evidence",
            truth_status="mapping_gap_candidate",
            review_status="evidence_pending",
            facts=[invalid_fact],
            obligations=["obligation:lexical-evidence"],
        )
        with self.assertRaisesRegex(ContractError, "evidence_support"):
            validate_opportunity_revision(value)

        reviewed = _revision(
            1,
            stage="seeded",
            realization="exact_lexeme",
            truth_status="reviewed_expression_opportunity",
            review_status="bilingual_reviewed_candidate",
            facts=[WIKIDICT_FACT],
            obligations=[],
        )
        with self.assertRaises(ContractError):
            validate_opportunity_revision(reviewed)

    def test_resource_gap_routes_to_data_repair_and_never_a_card(self):
        value = _revision(
            1,
            stage="seeded",
            realization="resource_gap",
            truth_status="resource_gap",
            review_status="evidence_pending",
            facts=[WIKIDICT_FACT],
            obligations=["repair:missing-target-resource"],
        )
        normalized = validate_opportunity_revision(value)
        self.assertEqual(normalized["route"], "data_repair")
        self.assertFalse(normalized["card_candidate_allowed"])

        invalid = copy.deepcopy(value)
        invalid["lifecycle_stage"] = "candidate_drafting"
        invalid["route"] = "data_repair"
        invalid["card_candidate_allowed"] = True
        invalid["revision"] = 2
        invalid["previous_revision_digest"] = "0" * 64
        with self.assertRaises(ContractError):
            validate_opportunity_revision(invalid)

    def test_reviewed_truth_requires_corroboration_and_attributed_review(self):
        facts = [LEXICAL_FACT, USAGE_FACT, REVIEW_FACT]
        value = _revision(
            1,
            stage="seeded",
            realization="exact_lexeme",
            truth_status="reviewed_expression_opportunity",
            review_status="bilingual_reviewed_candidate",
            facts=facts,
            obligations=[],
        )
        with self.assertRaisesRegex(ContractError, "lifecycle_stage"):
            validate_opportunity_revision(value)

        value["lifecycle_stage"] = "review"
        value["route"] = "opportunity_review"
        value["revision"] = 2
        value["previous_revision_digest"] = "0" * 64
        self.assertEqual(
            validate_opportunity_revision(value)["review_status"],
            "bilingual_reviewed_candidate",
        )
        value["evidence_facts"] = [LEXICAL_FACT, USAGE_FACT]
        with self.assertRaisesRegex(ContractError, "review_state"):
            validate_opportunity_revision(value)

    def test_candidate_and_publication_stages_require_reviewed_candidate_truth(self):
        seed = _complete_history()[0]
        invalid = _revision(
            2,
            stage="candidate_drafting",
            realization="free_paraphrase",
            truth_status="lexical_gap_hypothesis",
            review_status="bilingual_review_required",
            facts=[WIKIDICT_FACT] + _corroboration_facts("free_paraphrase"),
            obligations=[],
            previous=seed,
        )
        with self.assertRaisesRegex(ContractError, "candidate_gate"):
            validate_opportunity_revision(invalid)

        publication = copy.deepcopy(_complete_history()[-1])
        publication["publication_receipt_ids"] = []
        with self.assertRaisesRegex(ContractError, "publication_gate"):
            validate_opportunity_revision(publication)

    def test_candidate_and_publication_reject_unresolved_obligations(self):
        draft = copy.deepcopy(_complete_history()[2])
        draft["evidence_obligations"] = ["blocking:unresolved-sense-dispute"]
        with self.assertRaisesRegex(ContractError, "candidate_gate"):
            validate_opportunity_revision(draft)

        publication = copy.deepcopy(_complete_history()[3])
        publication["evidence_obligations"] = ["blocking:unresolved-sense-dispute"]
        with self.assertRaisesRegex(ContractError, "candidate_gate"):
            validate_opportunity_revision(publication)

    def test_counterevidence_requires_explicit_nonblocking_review_before_card_route(self):
        draft = copy.deepcopy(_complete_history()[2])
        counter = _counter_fact()
        draft["evidence_facts"].append(counter)
        draft["counterevidence_dispositions"] = [
            {
                "evidence_id": counter["evidence_id"],
                "status": "unresolved",
                "review_evidence_id": None,
            }
        ]
        with self.assertRaisesRegex(ContractError, "candidate_gate"):
            validate_opportunity_revision(draft)

        draft["counterevidence_dispositions"][0] = {
            "evidence_id": counter["evidence_id"],
            "status": "blocking",
            "review_evidence_id": REVIEW_FACT["evidence_id"],
        }
        with self.assertRaisesRegex(ContractError, "candidate_gate"):
            validate_opportunity_revision(draft)

        draft["counterevidence_dispositions"][0]["status"] = "adjudicated_nonblocking"
        self.assertTrue(validate_opportunity_revision(draft)["card_candidate_allowed"])

    def test_every_counterevidence_fact_must_have_a_realization_bound_disposition(self):
        review = copy.deepcopy(_complete_history()[1])
        counter = _counter_fact()
        review["evidence_facts"].append(counter)
        with self.assertRaisesRegex(ContractError, "counterevidence_disposition"):
            validate_opportunity_revision(review)

        review["counterevidence_dispositions"] = [
            {
                "evidence_id": counter["evidence_id"],
                "status": "adjudicated_nonblocking",
                "review_evidence_id": "review:missing",
            }
        ]
        with self.assertRaisesRegex(ContractError, "counterevidence_disposition"):
            validate_opportunity_revision(review)

    def test_nonpublication_revisions_cannot_carry_a_publication_receipt(self):
        for value in _complete_history()[:3]:
            invalid = copy.deepcopy(value)
            invalid["publication_receipt_ids"] = ["receipt:wrong-stage"]
            with self.subTest(stage=value["lifecycle_stage"]):
                with self.assertRaisesRegex(ContractError, "publication_gate"):
                    validate_opportunity_revision(invalid)

    def test_history_detects_predecessor_mutation_and_digest_mismatch(self):
        history = _complete_history()
        history[0]["evidence_facts"][0]["source_revision"] = "mutated"
        with self.assertRaises(ContractError):
            validate_opportunity_history(history)

        history = _complete_history()
        history[1]["previous_revision_digest"] = "f" * 64
        with self.assertRaisesRegex(ContractError, "revision_chain"):
            validate_opportunity_history(history)

    def test_history_rejects_evidence_removal_or_rewrite(self):
        history = _complete_history()
        history[2]["evidence_facts"] = [
            fact
            for fact in history[2]["evidence_facts"]
            if fact["evidence_id"] != WIKIDICT_FACT["evidence_id"]
        ]
        history[2]["previous_revision_digest"] = opportunity_revision_digest(history[1])
        history[3]["previous_revision_digest"] = opportunity_revision_digest(history[2])
        with self.assertRaisesRegex(ContractError, "evidence_overwrite"):
            validate_opportunity_history(history)

        history = _complete_history()
        for fact in history[2]["evidence_facts"]:
            if fact["evidence_id"] == WIKIDICT_FACT["evidence_id"]:
                fact["source_revision"] = "rewritten"
        history[3]["previous_revision_digest"] = opportunity_revision_digest(history[2])
        with self.assertRaisesRegex(ContractError, "evidence_overwrite"):
            validate_opportunity_history(history)

    def test_history_rejects_skipped_revision_duplicate_decision_and_stage_jump(self):
        for mutation, error in (
            (lambda history: history[1].update({"revision": 3}), "revision_chain"),
            (
                lambda history: history[1].update(
                    {"decision_id": history[0]["decision_id"]}
                ),
                "decision_replay",
            ),
            (
                lambda history: history[1].update(
                    {
                        "lifecycle_stage": "publication",
                        "route": "governed_publication",
                        "card_candidate_allowed": True,
                        "publication_receipt_ids": ["receipt:jump"],
                    }
                ),
                "lifecycle_transition",
            ),
        ):
            history = _complete_history()
            mutation(history)
            with self.subTest(error=error):
                with self.assertRaisesRegex(ContractError, error):
                    validate_opportunity_history(history)

    def test_new_publication_receipt_cannot_appear_outside_publication_stage(self):
        history = _complete_history()
        history[2]["publication_receipt_ids"] = ["receipt:too-early"]
        with self.assertRaisesRegex(ContractError, "publication_gate"):
            validate_opportunity_history(history)

    def test_unsupported_taxonomy_labels_fail_closed(self):
        base = _complete_history()[0]
        mutations = (
            ("target_realization", "binary_gap", "target_realization"),
            ("truth_status", "certain_absence", "truth_status"),
            ("lifecycle_stage", "auto_publish", "lifecycle_stage"),
            ("review_status", "machine_accepted", "review_status"),
            ("route", "learning_card", "route"),
        )
        for field, replacement, error in mutations:
            value = copy.deepcopy(base)
            value[field] = replacement
            with self.subTest(field=field):
                with self.assertRaisesRegex(ContractError, error):
                    validate_opportunity_revision(value)

        for kind in set(EVIDENCE_KINDS) | {"unsupported-evidence"}:
            if kind in EVIDENCE_KINDS:
                continue
            value = copy.deepcopy(base)
            value["evidence_facts"][0]["kind"] = kind
            with self.assertRaisesRegex(ContractError, "evidence_kind"):
                validate_opportunity_revision(value)

    def test_wrong_direction_language_and_identity_fail_closed(self):
        base = _complete_history()[0]
        same = copy.deepcopy(base)
        same["target_language"] = same["source_language"]
        with self.assertRaisesRegex(ContractError, "directed_pair"):
            validate_opportunity_revision(same)

        unsupported = copy.deepcopy(base)
        unsupported["target_language"] = "fr"
        with self.assertRaisesRegex(ContractError, "language"):
            validate_opportunity_revision(unsupported)

        identity = copy.deepcopy(base)
        identity["opportunity_id"] = "hapa.language.expression-opportunity:" + "0" * 64
        with self.assertRaisesRegex(ContractError, "opportunity_identity"):
            validate_opportunity_revision(identity)

    def test_stage_vocabulary_contains_requested_append_only_route(self):
        self.assertEqual(
            LIFECYCLE_STAGES[:4],
            ("seeded", "review", "candidate_drafting", "publication"),
        )

    def test_focused_documentation_names_every_label_and_avoids_absolute_claims(self):
        path = Path(__file__).resolve().parents[1] / "docs" / "EXPRESSION_OPPORTUNITY_TAXONOMY.md"
        text = path.read_text(encoding="utf-8")
        for label in TARGET_REALIZATIONS:
            with self.subTest(label=label):
                self.assertIn("`%s`" % label, text)
        for prohibited in ("un" + "translatable", "in" + "expressible"):
            with self.subTest(prohibited=prohibited):
                self.assertNotIn(prohibited, text.casefold())


if __name__ == "__main__":
    unittest.main()
