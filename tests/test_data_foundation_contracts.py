import copy
import datetime as dt
import json
import re
import unittest
from pathlib import Path

from hapa_language.contracts import ContractError
from hapa_language.data_contracts import (
    validate_card_candidate_brief,
    validate_corpus_edge,
    validate_expression_opportunity,
)


ROOT = Path(__file__).resolve().parents[1]
FIXTURE_PATH = ROOT / "tests" / "fixtures" / "data_foundation" / "contract_cases.json"
SCHEMAS = (
    "dataset-snapshot.schema.json",
    "dataset-import-receipt.schema.json",
    "corpus-edge.schema.json",
    "corpus-coverage.schema.json",
    "expression-opportunity.schema.json",
    "opportunity-score.schema.json",
    "opportunity-triage.schema.json",
    "card-candidate-brief.schema.json",
)
SCHEMA_FIXTURES = {
    "dataset-snapshot.schema.json": "dataset_snapshot",
    "dataset-import-receipt.schema.json": "dataset_import_receipt",
    "corpus-edge.schema.json": "corpus_edge",
    "corpus-coverage.schema.json": "corpus_coverage",
    "expression-opportunity.schema.json": "expression_opportunity",
    "opportunity-score.schema.json": "opportunity_score",
    "opportunity-triage.schema.json": "opportunity_triage",
    "card-candidate-brief.schema.json": "card_candidate_brief",
}


class FixtureSchemaError(ValueError):
    pass


def _resolve_pointer(document, reference):
    if not reference.startswith("#/"):
        raise FixtureSchemaError("fixture schemas may only use local references")
    current = document
    for encoded in reference[2:].split("/"):
        token = encoded.replace("~1", "/").replace("~0", "~")
        current = current[token]
    return current


def _type_matches(value, expected):
    checks = {
        "null": lambda item: item is None,
        "boolean": lambda item: isinstance(item, bool),
        "integer": lambda item: isinstance(item, int) and not isinstance(item, bool),
        "string": lambda item: isinstance(item, str),
        "array": lambda item: isinstance(item, list),
        "object": lambda item: isinstance(item, dict),
    }
    return checks[expected](value)


def _validate_fixture_schema(value, schema, document, path="$"):
    """Exercise the exact schema subset used by the packaged contract documents."""

    if schema is True:
        return
    if schema is False:
        raise FixtureSchemaError("%s is prohibited by a false schema" % path)

    if "$ref" in schema:
        return _validate_fixture_schema(value, _resolve_pointer(document, schema["$ref"]), document, path)
    if "oneOf" in schema:
        matches = 0
        for branch in schema["oneOf"]:
            try:
                _validate_fixture_schema(value, branch, document, path)
            except FixtureSchemaError:
                continue
            matches += 1
        if matches != 1:
            raise FixtureSchemaError("%s must match exactly one branch" % path)
    if "const" in schema and value != schema["const"]:
        raise FixtureSchemaError("%s violates const" % path)
    if "enum" in schema and value not in schema["enum"]:
        raise FixtureSchemaError("%s violates enum" % path)

    expected_types = schema.get("type")
    if expected_types is not None:
        if isinstance(expected_types, str):
            expected_types = [expected_types]
        if not any(_type_matches(value, expected) for expected in expected_types):
            raise FixtureSchemaError("%s violates type" % path)

    if isinstance(value, dict):
        required = schema.get("required", [])
        missing = sorted(set(required) - set(value))
        if missing:
            raise FixtureSchemaError("%s misses %s" % (path, ", ".join(missing)))
        properties = schema.get("properties", {})
        if schema.get("additionalProperties") is False:
            extras = sorted(set(value) - set(properties))
            if extras:
                raise FixtureSchemaError("%s has unknown fields %s" % (path, ", ".join(extras)))
        for key, child_schema in properties.items():
            if key in value:
                _validate_fixture_schema(value[key], child_schema, document, "%s.%s" % (path, key))
    if isinstance(value, list):
        if len(value) < schema.get("minItems", 0):
            raise FixtureSchemaError("%s violates minItems" % path)
        if "maxItems" in schema and len(value) > schema["maxItems"]:
            raise FixtureSchemaError("%s violates maxItems" % path)
        if schema.get("uniqueItems"):
            encoded = [json.dumps(item, sort_keys=True, separators=(",", ":")) for item in value]
            if len(encoded) != len(set(encoded)):
                raise FixtureSchemaError("%s violates uniqueItems" % path)
        prefix_items = schema.get("prefixItems", [])
        for index, child_schema in enumerate(prefix_items):
            if index < len(value):
                _validate_fixture_schema(
                    value[index], child_schema, document, "%s[%d]" % (path, index)
                )
        if len(value) > len(prefix_items):
            item_schema = schema.get("items")
            if item_schema is False:
                raise FixtureSchemaError("%s has items beyond prefixItems" % path)
            if item_schema is not None:
                for index, child in enumerate(value[len(prefix_items):], len(prefix_items)):
                    _validate_fixture_schema(
                        child, item_schema, document, "%s[%d]" % (path, index)
                    )
        if "contains" in schema:
            if not any(_fixture_matches(child, schema["contains"], document) for child in value):
                raise FixtureSchemaError("%s violates contains" % path)
    if isinstance(value, str):
        if len(value) < schema.get("minLength", 0):
            raise FixtureSchemaError("%s violates minLength" % path)
        if "maxLength" in schema and len(value) > schema["maxLength"]:
            raise FixtureSchemaError("%s violates maxLength" % path)
        if "pattern" in schema and re.search(schema["pattern"], value) is None:
            raise FixtureSchemaError("%s violates pattern" % path)
        if schema.get("format") == "date-time":
            try:
                parsed = dt.datetime.fromisoformat(value.replace("Z", "+00:00"))
                if parsed.tzinfo is None:
                    raise ValueError("timezone required")
            except ValueError as exc:
                raise FixtureSchemaError("%s violates date-time" % path) from exc
        if schema.get("format") == "date":
            try:
                dt.date.fromisoformat(value)
            except ValueError as exc:
                raise FixtureSchemaError("%s violates date" % path) from exc
    if isinstance(value, int) and not isinstance(value, bool):
        if "minimum" in schema and value < schema["minimum"]:
            raise FixtureSchemaError("%s violates minimum" % path)
        if "maximum" in schema and value > schema["maximum"]:
            raise FixtureSchemaError("%s violates maximum" % path)

    for branch in schema.get("allOf", []):
        _validate_fixture_schema(value, branch, document, path)
    if "if" in schema and _fixture_matches(value, schema["if"], document):
        _validate_fixture_schema(value, schema.get("then", {}), document, path)


def _fixture_matches(value, schema, document):
    try:
        _validate_fixture_schema(value, schema, document)
    except FixtureSchemaError:
        return False
    return True


class DataFoundationContractTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.fixture = json.loads(FIXTURE_PATH.read_text(encoding="utf-8"))
        cls.validators = {
            "corpus_edge": validate_corpus_edge,
            "expression_opportunity": validate_expression_opportunity,
            "card_candidate_brief": validate_card_candidate_brief,
        }

    def test_contract_fixture_truth_boundary_is_explicit(self):
        self.assertEqual(
            self.fixture["truth_status"],
            "synthetic_engineering_fixture_not_linguistic_evidence",
        )

    def test_positive_contract_fixtures_normalize_without_mutating_inputs(self):
        for name, validator in self.validators.items():
            with self.subTest(name=name):
                value = self.fixture["positive"][name]
                before = copy.deepcopy(value)
                normalized = validator(value)
                self.assertEqual(value, before)
                self.assertEqual(normalized, before)
                self.assertIsNot(normalized, value)

    def test_negative_fixture_mutations_fail_with_stable_codes(self):
        for mutation in self.fixture["negative_mutations"]:
            with self.subTest(mutation=mutation):
                name = mutation["validator"]
                value = copy.deepcopy(self.fixture["positive"][name])
                value[mutation["field"]] = mutation["value"]
                with self.assertRaises(ContractError) as caught:
                    self.validators[name](value)
                self.assertEqual(caught.exception.code, mutation["error_code"])

    def test_mapping_gap_requires_an_evidence_obligation(self):
        value = copy.deepcopy(self.fixture["positive"]["expression_opportunity"])
        value["evidence_obligations"] = []
        with self.assertRaisesRegex(ContractError, "evidence_obligation"):
            validate_expression_opportunity(value)

    def test_reviewed_truth_requires_a_reviewed_candidate_state(self):
        value = copy.deepcopy(self.fixture["positive"]["expression_opportunity"])
        value["truth_status"] = "reviewed_expression_opportunity"
        value["evidence_obligations"] = []
        value["review_status"] = "unreviewed"
        with self.assertRaisesRegex(ContractError, "review_state"):
            validate_expression_opportunity(value)
        value["review_status"] = "bilingual_reviewed_candidate"
        self.assertEqual(
            validate_expression_opportunity(value)["truth_status"],
            "reviewed_expression_opportunity",
        )

    def test_ineligible_title_rows_cannot_look_like_eligible_observations(self):
        value = copy.deepcopy(self.fixture["positive"]["corpus_edge"])
        value["eligibility"] = "quarantined_non_main_namespace"
        with self.assertRaisesRegex(ContractError, "truth_status"):
            validate_corpus_edge(value)
        value["truth_status"] = "quarantined_source_observation"
        self.assertEqual(
            validate_corpus_edge(value)["truth_status"],
            "quarantined_source_observation",
        )

    def test_lexical_gap_hypothesis_requires_free_paraphrase_and_two_evidence_channels(self):
        value = copy.deepcopy(self.fixture["positive"]["expression_opportunity"])
        value.update(
            {
                "truth_status": "lexical_gap_hypothesis",
                "target_realization": "free_paraphrase",
                "evidence_obligations": [],
                "lexical_evidence_ids": ["lexical:evidence:1"],
                "usage_evidence_ids": [],
            }
        )
        with self.assertRaisesRegex(ContractError, "lexical_gap_gate"):
            validate_expression_opportunity(value)
        value["usage_evidence_ids"] = ["usage:evidence:1"]
        self.assertEqual(
            validate_expression_opportunity(value)["truth_status"],
            "lexical_gap_hypothesis",
        )
        value["usage_evidence_ids"] = ["lexical:evidence:1"]
        with self.assertRaisesRegex(ContractError, "lexical_gap_gate"):
            validate_expression_opportunity(value)

    def test_opportunity_direction_and_card_review_requirements_are_strict(self):
        opportunity = copy.deepcopy(self.fixture["positive"]["expression_opportunity"])
        opportunity["target_language"] = opportunity["source_language"]
        with self.assertRaisesRegex(ContractError, "directed_pair"):
            validate_expression_opportunity(opportunity)

        brief = copy.deepcopy(self.fixture["positive"]["card_candidate_brief"])
        brief["review_requirements"] = ["machine_self_acceptance"]
        with self.assertRaisesRegex(ContractError, "review_requirement"):
            validate_card_candidate_brief(brief)

    def test_all_eight_positive_instances_validate_against_their_exact_schemas(self):
        for schema_name, fixture_name in SCHEMA_FIXTURES.items():
            with self.subTest(schema=schema_name):
                schema = json.loads((ROOT / "schemas" / schema_name).read_text(encoding="utf-8"))
                _validate_fixture_schema(self.fixture["positive"][fixture_name], schema, schema)

    def test_all_eight_schemas_have_a_rejected_instance_fixture(self):
        observed = set()
        for mutation in self.fixture["schema_negative_mutations"]:
            schema_name = mutation["schema"]
            fixture_name = SCHEMA_FIXTURES[schema_name]
            value = copy.deepcopy(self.fixture["positive"][fixture_name])
            value[mutation["field"]] = mutation["value"]
            schema = json.loads((ROOT / "schemas" / schema_name).read_text(encoding="utf-8"))
            with self.subTest(schema=schema_name):
                with self.assertRaises(FixtureSchemaError):
                    _validate_fixture_schema(value, schema, schema)
            observed.add(schema_name)
        self.assertEqual(observed, set(SCHEMAS))

    def test_all_data_foundation_schemas_are_closed_draft_2020_12_documents(self):
        for name in SCHEMAS:
            with self.subTest(name=name):
                schema = json.loads((ROOT / "schemas" / name).read_text(encoding="utf-8"))
                self.assertEqual(schema["$schema"], "https://json-schema.org/draft/2020-12/schema")
                self.assertFalse(schema["additionalProperties"])
                self.assertIn("schema_version", schema["required"])

    def test_machine_candidate_schemas_forbid_teaching_acceptance_and_publication(self):
        opportunity = json.loads(
            (ROOT / "schemas" / "expression-opportunity.schema.json").read_text(encoding="utf-8")
        )
        brief = json.loads(
            (ROOT / "schemas" / "card-candidate-brief.schema.json").read_text(encoding="utf-8")
        )
        triage = json.loads(
            (ROOT / "schemas" / "opportunity-triage.schema.json").read_text(encoding="utf-8")
        )
        for schema in (opportunity, brief):
            self.assertEqual(schema["properties"]["accepted_for_teaching"]["const"], False)
            self.assertEqual(schema["properties"]["publication_status"]["const"], "not_published")
        self.assertEqual(triage["properties"]["publication_side_effect"]["const"], False)
        self.assertNotIn("publish", triage["properties"]["action"]["enum"])


if __name__ == "__main__":
    unittest.main()
