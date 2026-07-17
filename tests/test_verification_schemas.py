import copy
import json
import unittest
from pathlib import Path

from hapa_language.contracts import (
    EXTERNAL_MAPPING_TYPES,
    ContractError,
    validate_external_mapping,
)
from hapa_language.events import canonical_json


ROOT = Path(__file__).resolve().parents[1]
SCHEMA_ROOT = ROOT / "schemas"
SCHEMA_DRAFT = "https://json-schema.org/draft/2020-12/schema"
EXPECTED_SCHEMAS = frozenset(
    {
        "artifact-conflict-projection.schema.json",
        "artifact-lineage-action.schema.json",
        "artifact-lineage-receipt.schema.json",
        "artifact.schema.json",
        "anvil-validation-report.schema.json",
        "card-candidate-brief.schema.json",
        "card-manifest.schema.json",
        "card-plane-export.schema.json",
        "card-plane-receipt.schema.json",
        "card-plane-status.schema.json",
        "claim.schema.json",
        "construction.schema.json",
        "corpus-coverage.schema.json",
        "corpus-edge.schema.json",
        "curated-view.schema.json",
        "dataset-import-receipt.schema.json",
        "dataset-snapshot.schema.json",
        "evidence-source-catalog.schema.json",
        "expression-opportunity.schema.json",
        "export-bundle.schema.json",
        "identity.schema.json",
        "learner.schema.json",
        "meaning-graph.schema.json",
        "multimodal-timeline.schema.json",
        "opportunity-score.schema.json",
        "opportunity-discovery-record.schema.json",
        "opportunity-triage.schema.json",
        "pronunciation-evidence.schema.json",
        "recommendation-profile.schema.json",
        "recommendation-projection.schema.json",
        "recovery-command.schema.json",
        "recovery-context.schema.json",
        "recovery-dispatch.schema.json",
        "recovery-error.schema.json",
        "recovery-record.schema.json",
        "recovery-status.schema.json",
        "review-action.schema.json",
        "review-case.schema.json",
        "trajectory.schema.json",
        "wikidict-source-catalog.schema.json",
        "wiktionary-acquisition-custody.schema.json",
        "hapa-card-envelope.schema.json",
        "hapa-card-event.schema.json",
    }
)


def _schema_documents():
    return {
        path.name: json.loads(path.read_text(encoding="utf-8"))
        for path in sorted(SCHEMA_ROOT.glob("*.schema.json"))
    }


def _walk(value, path="$"):
    yield path, value
    if isinstance(value, dict):
        for key in sorted(value):
            yield from _walk(value[key], "%s.%s" % (path, key))
    elif isinstance(value, list):
        for index, item in enumerate(value):
            yield from _walk(item, "%s[%d]" % (path, index))


def _resolve_pointer(document, pointer):
    current = document
    if not pointer:
        return current
    if not pointer.startswith("/"):
        raise AssertionError("JSON Pointer must start with '/': %s" % pointer)
    for encoded in pointer[1:].split("/"):
        token = encoded.replace("~1", "/").replace("~0", "~")
        if not isinstance(current, dict) or token not in current:
            raise AssertionError("unresolved JSON Pointer token: %s" % token)
        current = current[token]
    return current


class VerificationSchemaTests(unittest.TestCase):
    def test_all_committed_schemas_are_closed_exact_draft_contracts(self):
        documents = _schema_documents()
        self.assertEqual(set(documents), set(EXPECTED_SCHEMAS))
        identifiers = []
        for name, schema in documents.items():
            with self.subTest(schema=name):
                self.assertEqual(schema.get("$schema"), SCHEMA_DRAFT)
                self.assertIsInstance(schema.get("$id"), str)
                self.assertTrue(schema["$id"].strip())
                self.assertIsInstance(schema.get("title"), str)
                self.assertTrue(schema["title"].strip())
                if "oneOf" in schema:
                    variants = []
                    self.assertIsInstance(schema["oneOf"], list)
                    self.assertTrue(schema["oneOf"])
                    for index, branch in enumerate(schema["oneOf"]):
                        self.assertEqual(
                            set(branch),
                            {"$ref"},
                            "%s oneOf[%d] must be one exact local reference"
                            % (name, index),
                        )
                        reference = branch["$ref"]
                        self.assertTrue(
                            reference.startswith("#/"),
                            "%s oneOf[%d] must resolve inside its committed schema"
                            % (name, index),
                        )
                        variants.append(
                            ("oneOf[%d]" % index, _resolve_pointer(schema, reference[1:]))
                        )
                else:
                    variants = [("root", schema)]

                for variant_path, variant in variants:
                    self.assertEqual(variant.get("type"), "object", variant_path)
                    self.assertIs(
                        variant.get("additionalProperties"), False, variant_path
                    )
                    properties = variant.get("properties")
                    required = variant.get("required")
                    self.assertIsInstance(properties, dict, variant_path)
                    self.assertIsInstance(required, list, variant_path)
                    self.assertEqual(
                        set(required),
                        set(properties),
                        "%s %s fields must be explicit and required"
                        % (name, variant_path),
                    )
                    self.assertEqual(
                        len(required),
                        len(set(required)),
                        "%s %s repeats required fields" % (name, variant_path),
                    )
                identifiers.append(schema["$id"])
        self.assertEqual(len(identifiers), len(set(identifiers)))

    def test_every_local_and_cross_file_schema_reference_resolves(self):
        documents = _schema_documents()
        references = 0
        for source_name, source in documents.items():
            for path, value in _walk(source):
                if not isinstance(value, dict) or "$ref" not in value:
                    continue
                references += 1
                reference = value["$ref"]
                self.assertIsInstance(reference, str, "%s %s" % (source_name, path))
                target_name, marker, pointer = reference.partition("#")
                self.assertFalse(
                    "://" in target_name,
                    "%s %s uses an unpinned remote schema reference" % (source_name, path),
                )
                resolved_name = target_name or source_name
                self.assertIn(
                    resolved_name,
                    documents,
                    "%s %s references missing schema %s"
                    % (source_name, path, resolved_name),
                )
                target = documents[resolved_name]
                _resolve_pointer(target, pointer if marker else "")
        self.assertGreaterEqual(references, 100)

    def test_external_mapping_taxonomy_and_invalid_mutations_are_exact(self):
        base = {
            "system": "example.org",
            "external_id": "sense/4",
            "mapping_type": "exact",
            "evidence_ids": ["evidence:1"],
            "scope": {"language": "it"},
            "extensions": {},
        }
        observed = set()
        for mapping_type in sorted(EXTERNAL_MAPPING_TYPES):
            fixture = copy.deepcopy(base)
            fixture["mapping_type"] = mapping_type
            normalized = validate_external_mapping(fixture)
            observed.add(normalized["mapping_type"])
            self.assertEqual(normalized["scope"], fixture["scope"])
            self.assertIsNot(normalized["scope"], fixture["scope"])
        self.assertEqual(observed, set(EXTERNAL_MAPPING_TYPES))
        self.assertEqual(len(observed), 10)

        for mutation in ("EXACT", " exact", "same_as", "", None, 1):
            fixture = copy.deepcopy(base)
            fixture["mapping_type"] = mutation
            with self.subTest(mutation=mutation):
                with self.assertRaises(ContractError) as caught:
                    validate_external_mapping(fixture)
                self.assertIn(caught.exception.code, {"mapping_type", "type"})
                self.assertEqual(caught.exception.path, "$.mapping_type")
                self.assertNotIn("sense/4", canonical_json(caught.exception.as_dict()))


if __name__ == "__main__":
    unittest.main()
