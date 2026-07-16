import copy
import json
import tempfile
import unittest
from pathlib import Path

from hapa_language.evidence_catalog import (
    CATALOG_TRUTH_STATUS,
    CORE_LANGUAGES,
    EVIDENCE_ROLES,
    REQUIRED_SOURCE_IDS,
    EvidenceCatalogError,
    catalog_digest,
    load_evidence_source_catalog,
    validate_evidence_source_catalog,
)
from tests.test_data_foundation_contracts import (
    FixtureSchemaError,
    _validate_fixture_schema,
)


ROOT = Path(__file__).resolve().parents[1]
CATALOG_PATH = ROOT / "data" / "evidence" / "source-catalog.json"
EXPECTED_DIGEST = "d3c3761fac0407f2cebc51124ecbfb8bc6273e91ff29c6b1233c571538a999b5"


class EvidenceSourceCatalogTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.value = json.loads(CATALOG_PATH.read_text(encoding="utf-8"))

    def test_closed_catalog_validates_without_mutating_input(self):
        before = copy.deepcopy(self.value)
        normalized = validate_evidence_source_catalog(self.value)
        self.assertEqual(self.value, before)
        self.assertEqual(normalized, before)
        self.assertIsNot(normalized, self.value)
        self.assertIsNot(normalized["sources"], self.value["sources"])
        self.assertEqual(normalized["truth_status"], CATALOG_TRUTH_STATUS)
        self.assertEqual(tuple(normalized["languages"]), CORE_LANGUAGES)
        self.assertEqual(tuple(normalized["roles"]), EVIDENCE_ROLES)

    def test_catalog_digest_is_stable_and_binds_rights_and_debt(self):
        self.assertEqual(catalog_digest(self.value), EXPECTED_DIGEST)
        changed = copy.deepcopy(self.value)
        changed["sources"][1]["license"]["obligations"].append(
            "retain one additional attribution fact"
        )
        self.assertNotEqual(catalog_digest(changed), EXPECTED_DIGEST)

    def test_every_language_role_has_an_explicit_source_and_truthful_state(self):
        normalized = validate_evidence_source_catalog(self.value)
        for language in CORE_LANGUAGES:
            self.assertEqual(set(normalized["coverage"][language]), set(EVIDENCE_ROLES))
            for role in EVIDENCE_ROLES:
                self.assertTrue(
                    any(
                        language in source["languages"] and role in source["roles"]
                        for source in normalized["sources"]
                    ),
                    (language, role),
                )
        self.assertTrue(
            all(
                normalized["coverage"][language]["alignment_seed"]
                == "acquired_seed_only"
                for language in CORE_LANGUAGES
            )
        )
        self.assertTrue(
            all(
                normalized["coverage"][language]["annotation"]
                == "reviewer_unavailable"
                for language in CORE_LANGUAGES
            )
        )

    def test_required_source_family_identity_is_runtime_schema_closed(self):
        normalized = validate_evidence_source_catalog(self.value)
        self.assertEqual(
            tuple(source["source_id"] for source in normalized["sources"]),
            REQUIRED_SOURCE_IDS,
        )
        schema = json.loads(
            (ROOT / "schemas" / "evidence-source-catalog.schema.json").read_text(
                encoding="utf-8"
            )
        )
        _validate_fixture_schema(self.value, schema, schema)

    def test_unacquired_sources_never_fabricate_versions_digests_or_promotion(self):
        normalized = validate_evidence_source_catalog(self.value)
        for source in normalized["sources"]:
            if source["acquisition_status"] in {"not_acquired", "rights_blocked"}:
                self.assertEqual(source["version"]["status"], "unselected")
                self.assertIsNone(source["version"]["value"])
                self.assertEqual(source["digest"]["status"], "required_before_use")
                self.assertIsNone(source["digest"]["value"])
                self.assertFalse(source["selected_for_promotion"])

    def test_cc0_wikidict_and_share_alike_lexical_planes_are_separate(self):
        normalized = validate_evidence_source_catalog(self.value)
        wikidict = next(
            source for source in normalized["sources"]
            if source["source_id"] == "wikidict-legacy-core-six"
        )
        wiktionary = next(
            source for source in normalized["sources"]
            if source["source_id"] == "wiktionary-dumps-core-six"
        )
        self.assertEqual(wikidict["license"]["expression"], "CC0-1.0")
        self.assertFalse(wikidict["selected_for_promotion"])
        self.assertNotEqual(wikidict["license_plane"], wiktionary["license_plane"])
        self.assertTrue(wiktionary["license"]["share_alike"])
        self.assertEqual(wiktionary["license"]["export_policy"], "conditional_per_record")

    def test_opus_and_unimorph_require_per_member_rights_closure(self):
        normalized = validate_evidence_source_catalog(self.value)
        for source_id in ("opus-per-corpus-core-six", "unimorph-per-language-core-six"):
            source = next(
                source for source in normalized["sources"]
                if source["source_id"] == source_id
            )
            self.assertEqual(source["acquisition_status"], "rights_blocked")
            self.assertEqual(source["license"]["status"], "mixed_per_member")
            self.assertEqual(source["license"]["export_policy"], "conditional_per_member")
            self.assertEqual(
                source["license"]["local_backup_policy"], "conditional_per_member"
            )

    def test_private_annotation_plane_is_export_never_and_reviewer_unavailable(self):
        normalized = validate_evidence_source_catalog(self.value)
        source = next(
            source for source in normalized["sources"]
            if source["source_id"] == "hapa-private-bilingual-annotation"
        )
        self.assertEqual(source["license"]["export_policy"], "local_private_export_never")
        self.assertEqual(
            source["license"]["local_backup_policy"], "local_private_encrypted_only"
        )
        self.assertEqual(source["non_promoting_fallback"], "reviewer_unavailable")

    def test_promotion_and_offline_boundaries_fail_closed(self):
        cases = []
        network = copy.deepcopy(self.value)
        network["selection_policy"]["network_during_query"] = True
        cases.append((network, "offline_boundary"))

        pivot = copy.deepcopy(self.value)
        pivot["selection_policy"]["wikidict_promotion_allowed"] = True
        cases.append((pivot, "promotion_boundary"))

        seed_promoted = copy.deepcopy(self.value)
        seed_promoted["sources"][0]["selected_for_promotion"] = True
        cases.append((seed_promoted, "promotion_boundary"))

        seed_role_laundered = copy.deepcopy(self.value)
        seed_role_laundered["sources"][0]["roles"].append("lexical_sense")
        seed_role_laundered["sources"][0]["selected_for_promotion"] = True
        cases.append((seed_role_laundered, "promotion_boundary"))

        fabricated = copy.deepcopy(self.value)
        fabricated["sources"][1]["digest"]["value"] = "a" * 64
        cases.append((fabricated, "digest_debt"))

        rights_laundered = copy.deepcopy(self.value)
        source = rights_laundered["sources"][1]
        source["acquisition_status"] = "acquired_verified"
        source["version"] = {
            "status": "pinned",
            "value": "unsafe-v1",
            "pin_strategy": "hostile fixture",
        }
        source["digest"] = {
            "status": "verified",
            "algorithm": "sha256",
            "value": "b" * 64,
            "strategy": "hostile fixture",
        }
        source["license"] = {
            "status": "unverified",
            "expression": "unknown",
            "authority_url": "https://example.invalid/license",
            "attribution_required": False,
            "share_alike": False,
            "export_policy": "not_authorized",
            "local_backup_policy": "not_eligible_until_rights_verified",
            "obligations": ["resolve rights"],
        }
        source["selected_for_promotion"] = True
        cases.append((rights_laundered, "license_boundary"))

        for value, code in cases:
            with self.subTest(code=code):
                with self.assertRaises(EvidenceCatalogError) as caught:
                    validate_evidence_source_catalog(value)
                self.assertEqual(caught.exception.code, code)

    def test_license_boundary_mutations_fail_with_stable_codes(self):
        per_record = copy.deepcopy(self.value)
        per_record["sources"][1]["license"]["export_policy"] = "permitted_with_obligations"
        with self.assertRaises(EvidenceCatalogError) as caught:
            validate_evidence_source_catalog(per_record)
        self.assertEqual(caught.exception.code, "license_boundary")

        reserved_plane = copy.deepcopy(self.value)
        reserved_plane["sources"][2]["license_plane"] = reserved_plane["sources"][0][
            "license_plane"
        ]
        with self.assertRaises(EvidenceCatalogError) as caught:
            validate_evidence_source_catalog(reserved_plane)
        self.assertEqual(caught.exception.code, "license_boundary")

        shared_plane = copy.deepcopy(self.value)
        shared_plane["sources"][1]["license_plane"] = shared_plane["sources"][0][
            "license_plane"
        ]
        with self.assertRaises(EvidenceCatalogError) as caught:
            validate_evidence_source_catalog(shared_plane)
        self.assertEqual(caught.exception.code, "license_boundary")

        private_export = copy.deepcopy(self.value)
        private_export["sources"][-1]["license"][
            "export_policy"
        ] = "permitted_with_obligations"
        private_export["sources"][-1]["license"][
            "local_backup_policy"
        ] = "eligible_with_obligations"
        with self.assertRaises(EvidenceCatalogError) as caught:
            validate_evidence_source_catalog(private_export)
        self.assertEqual(caught.exception.code, "privacy_boundary")

        renamed_private = copy.deepcopy(self.value)
        renamed_private["sources"][-1]["source_id"] = "renamed-private-annotation"
        renamed_private["sources"][-1]["license_plane"] = "ordinary-annotation"
        renamed_private["sources"][-1]["license"][
            "export_policy"
        ] = "permitted_with_obligations"
        renamed_private["sources"][-1]["license"][
            "local_backup_policy"
        ] = "eligible_with_obligations"
        with self.assertRaises(EvidenceCatalogError) as caught:
            validate_evidence_source_catalog(renamed_private)
        self.assertEqual(caught.exception.code, "privacy_boundary")

    def test_public_source_id_laundering_cannot_promote_share_alike_as_cc0(self):
        value = copy.deepcopy(self.value)
        source = value["sources"][1]
        source["source_id"] = "laundered-public-source"
        source["acquisition_status"] = "acquired_verified"
        source["version"] = {
            "status": "pinned",
            "value": "hostile-v1",
            "pin_strategy": "hostile fixture",
        }
        source["digest"] = {
            "status": "verified",
            "algorithm": "sha256",
            "value": "c" * 64,
            "strategy": "hostile fixture",
        }
        source["license"] = {
            "status": "verified_single",
            "expression": "CC0-1.0",
            "authority_url": "https://dumps.wikimedia.org/legal.html",
            "attribution_required": False,
            "share_alike": False,
            "export_policy": "permitted_with_obligations",
            "local_backup_policy": "eligible_with_obligations",
            "obligations": ["hostile fixture claims no upstream obligations"],
        }
        source["license_plane"] = "laundered_public_cc0"
        source["selected_for_promotion"] = True

        with self.assertRaises(EvidenceCatalogError) as caught:
            validate_evidence_source_catalog(value)
        self.assertEqual(caught.exception.code, "source_family_closure")

        schema = json.loads(
            (ROOT / "schemas" / "evidence-source-catalog.schema.json").read_text(
                encoding="utf-8"
            )
        )
        with self.assertRaises(FixtureSchemaError):
            _validate_fixture_schema(value, schema, schema)

    def test_required_source_authority_roles_and_license_family_are_bound(self):
        schema = json.loads(
            (ROOT / "schemas" / "evidence-source-catalog.schema.json").read_text(
                encoding="utf-8"
            )
        )
        cases = []
        authority = copy.deepcopy(self.value)
        authority["sources"][1]["authority_url"] = "https://example.invalid/dumps"
        cases.append(authority)
        roles = copy.deepcopy(self.value)
        roles["sources"][2]["roles"].append("monolingual_usage")
        cases.append(roles)
        expression = copy.deepcopy(self.value)
        expression["sources"][3]["license"]["expression"] = "CC0-1.0"
        cases.append(expression)

        for index, value in enumerate(cases):
            with self.subTest(index=index):
                with self.assertRaises(EvidenceCatalogError) as caught:
                    validate_evidence_source_catalog(value)
                self.assertEqual(caught.exception.code, "license_boundary")
                with self.assertRaises(FixtureSchemaError):
                    _validate_fixture_schema(value, schema, schema)

    def test_missing_language_role_source_fails_instead_of_looking_complete(self):
        value = copy.deepcopy(self.value)
        for source in value["sources"]:
            if "annotation" in source["roles"]:
                source["languages"].remove("ko")
        with self.assertRaises(EvidenceCatalogError) as caught:
            validate_evidence_source_catalog(value)
        self.assertEqual(caught.exception.code, "coverage_source")
        self.assertEqual(caught.exception.path, "$.coverage.ko.annotation")

    def test_coverage_state_cannot_claim_acquisition_that_sources_do_not_have(self):
        value = copy.deepcopy(self.value)
        value["coverage"]["en"]["lexical_sense"] = "acquired_seed_only"
        with self.assertRaises(EvidenceCatalogError) as caught:
            validate_evidence_source_catalog(value)
        self.assertEqual(caught.exception.code, "coverage_state")
        self.assertEqual(caught.exception.path, "$.coverage.en.lexical_sense")

    def test_loader_is_local_only_and_refuses_symlink_catalogs(self):
        loaded = load_evidence_source_catalog(CATALOG_PATH)
        self.assertEqual(loaded["catalog_id"], self.value["catalog_id"])
        with tempfile.TemporaryDirectory() as directory:
            link = Path(directory) / "catalog.json"
            link.symlink_to(CATALOG_PATH)
            with self.assertRaises(EvidenceCatalogError) as caught:
                load_evidence_source_catalog(link)
            self.assertEqual(caught.exception.code, "unsafe_path")

    def test_schema_is_closed_draft_2020_12_and_matches_catalog_fields(self):
        schema = json.loads(
            (ROOT / "schemas" / "evidence-source-catalog.schema.json").read_text(
                encoding="utf-8"
            )
        )
        self.assertEqual(
            schema["$schema"], "https://json-schema.org/draft/2020-12/schema"
        )
        self.assertIs(schema["additionalProperties"], False)
        self.assertEqual(set(schema["required"]), set(schema["properties"]))
        self.assertEqual(set(schema["required"]), set(self.value))

    def test_runtime_and_json_schema_share_hostile_boundary_fixtures(self):
        schema = json.loads(
            (ROOT / "schemas" / "evidence-source-catalog.schema.json").read_text(
                encoding="utf-8"
            )
        )
        _validate_fixture_schema(self.value, schema, schema)

        cases = []
        invalid_id = copy.deepcopy(self.value)
        invalid_id["catalog_id"] = "INVALID ID"
        cases.append(invalid_id)
        invalid_date = copy.deepcopy(self.value)
        invalid_date["reviewed_on"] = "not-a-date"
        cases.append(invalid_date)
        seed_promoted = copy.deepcopy(self.value)
        seed_promoted["sources"][0]["selected_for_promotion"] = True
        cases.append(seed_promoted)
        fabricated = copy.deepcopy(self.value)
        fabricated["sources"][1]["digest"]["value"] = "a" * 64
        cases.append(fabricated)
        reserved_plane = copy.deepcopy(self.value)
        reserved_plane["sources"][2]["license_plane"] = reserved_plane["sources"][0][
            "license_plane"
        ]
        cases.append(reserved_plane)
        private_export = copy.deepcopy(self.value)
        private_export["sources"][-1]["license"][
            "export_policy"
        ] = "permitted_with_obligations"
        private_export["sources"][-1]["license"][
            "local_backup_policy"
        ] = "eligible_with_obligations"
        cases.append(private_export)

        for index, value in enumerate(cases):
            with self.subTest(index=index):
                with self.assertRaises(EvidenceCatalogError):
                    validate_evidence_source_catalog(value)
                with self.assertRaises(FixtureSchemaError):
                    _validate_fixture_schema(value, schema, schema)

    def test_catalog_identity_date_and_unicode_are_runtime_validated(self):
        cases = []
        invalid_id = copy.deepcopy(self.value)
        invalid_id["catalog_id"] = "INVALID ID"
        cases.append((invalid_id, "identifier"))
        invalid_date = copy.deepcopy(self.value)
        invalid_date["reviewed_on"] = "2026-02-31"
        cases.append((invalid_date, "date"))
        invalid_unicode = copy.deepcopy(self.value)
        invalid_unicode["sources"][0]["name"] = "bad\ud800text"
        cases.append((invalid_unicode, "utf8"))
        for value, code in cases:
            with self.subTest(code=code):
                with self.assertRaises(EvidenceCatalogError) as caught:
                    validate_evidence_source_catalog(value)
                self.assertEqual(caught.exception.code, code)
                if code == "utf8":
                    with self.assertRaises(EvidenceCatalogError):
                        catalog_digest(value)


if __name__ == "__main__":
    unittest.main()
