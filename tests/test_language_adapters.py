import hashlib
import json
import sys
import unicodedata
import unittest

from hapa_language.language_adapters import (
    ADAPTER_RESULT_SCHEMA,
    CORE_LANGUAGES,
    CORE_REGISTRY,
    CORE_REGISTRY_VERSION,
    LanguageAdapterError,
    LanguageAdapterRegistry,
    LanguageSpec,
    adapt_text,
    parse_language_tag,
)


class LanguageAdapterRegistryTests(unittest.TestCase):
    def test_core_pack_is_exact_closed_six_and_registry_is_immutable(self):
        self.assertEqual(CORE_LANGUAGES, ("en", "it", "ja", "zh", "vi", "ko"))
        self.assertEqual(set(CORE_REGISTRY.languages), set(CORE_LANGUAGES))
        self.assertEqual(len(CORE_REGISTRY.languages), 6)
        self.assertEqual(CORE_REGISTRY.registry_version, CORE_REGISTRY_VERSION)
        self.assertEqual(
            CORE_REGISTRY.describe()["registry_mutability"],
            "immutable_copy_on_expand",
        )
        self.assertFalse(hasattr(CORE_REGISTRY, "register"))

    def test_expansion_is_copy_on_write_and_not_hard_coded_to_six(self):
        expanded = CORE_REGISTRY.with_language(
            LanguageSpec("fr", "French", "orthographic_spans", ("Latn",)),
            registry_version="hapa.language.text-adapter-registry.core-six-plus-fr.v1",
        )
        self.assertNotIn("fr", CORE_REGISTRY.languages)
        self.assertIn("fr", expanded.languages)
        result = expanded.adapt("fr-CA", "l'heure bleue")
        self.assertEqual(result["language"]["declared_region"], "CA")
        self.assertFalse(result["language_registration"]["lexical_inference"])
        self.assertNotEqual(expanded.registry_digest, CORE_REGISTRY.registry_digest)

    def test_expansion_requires_new_version_and_unique_primary_language(self):
        french = LanguageSpec("fr", "French", "orthographic_spans", ("Latn",))
        with self.assertRaisesRegex(LanguageAdapterError, "new explicit version") as caught:
            CORE_REGISTRY.with_language(
                french, registry_version=CORE_REGISTRY.registry_version
            )
        self.assertEqual(caught.exception.code, "registry_version_reuse")
        with self.assertRaises(LanguageAdapterError) as duplicate:
            CORE_REGISTRY.with_language(
                LanguageSpec("en", "English copy", "whole_text", ("Latn",)),
                registry_version="different.v1",
            )
        self.assertEqual(duplicate.exception.code, "duplicate_language")

    def test_runtime_and_unicode_identity_are_explicit_and_stable(self):
        first = CORE_REGISTRY.identity()
        second = CORE_REGISTRY.identity()
        self.assertEqual(first, second)
        self.assertEqual(
            first["runtime"]["python_version"],
            "%d.%d.%d"
            % (sys.version_info.major, sys.version_info.minor, sys.version_info.micro),
        )
        self.assertEqual(first["runtime"]["unicodedata_version"], unicodedata.unidata_version)
        self.assertEqual(first["runtime"]["normalization_form"], "NFC")
        self.assertTrue(first["exact_source_identity_runtime_independent"])
        self.assertEqual(len(first["registry_digest"]), 64)
        prefix = "urn:hapa:language:text-adapter:sha256:"
        self.assertTrue(first["adapter_identity_id"].startswith(prefix))
        identity_digest = first["adapter_identity_id"][len(prefix) :]
        self.assertEqual(len(identity_digest), 64)
        self.assertTrue(all(character in "0123456789abcdef" for character in identity_digest))

    def test_registry_rejects_invalid_specs_and_versions(self):
        normalized = LanguageSpec("fr", "French", "orthographic_spans", ["Latn"])
        self.assertEqual(normalized.allowed_declared_scripts, ("Latn",))
        with self.assertRaises(LanguageAdapterError) as caught:
            LanguageSpec("EN", "English", "orthographic_spans", ("Latn",))
        self.assertEqual(caught.exception.code, "invalid_language_spec")
        with self.assertRaises(LanguageAdapterError) as caught:
            LanguageSpec("fr", "French", "words", ("Latn",))
        self.assertEqual(caught.exception.code, "invalid_segmentation_policy")
        with self.assertRaises(LanguageAdapterError) as caught:
            LanguageSpec("fr", "French", "orthographic_spans", ("latn",))
        self.assertEqual(caught.exception.code, "invalid_script_registry")
        with self.assertRaises(LanguageAdapterError) as caught:
            LanguageAdapterRegistry(
                [LanguageSpec("fr", "French", "whole_text", ("Latn",))],
                registry_version="spaces are not valid",
            )
        self.assertEqual(caught.exception.code, "invalid_registry_version")


class LanguageTagTests(unittest.TestCase):
    def test_explicit_bcp47_subtags_are_preserved_without_likely_subtags(self):
        generic = parse_language_tag("zh")
        self.assertIsNone(generic["declared_script"])
        self.assertEqual(generic["script_status"], "unknown_not_inferred")
        self.assertEqual(generic["variety_status"], "unknown_not_inferred")

        regional = parse_language_tag("ZH-hAnT-tw-1996")
        self.assertEqual(regional["source_tag"], "ZH-hAnT-tw-1996")
        self.assertEqual(regional["canonical_tag"], "zh-Hant-TW-1996")
        self.assertEqual(regional["declared_script"], "Hant")
        self.assertEqual(regional["declared_region"], "TW")
        self.assertEqual(regional["declared_variants"], ["1996"])
        self.assertEqual(regional["script_status"], "explicit_subtag")
        self.assertEqual(regional["variety_status"], "explicit_subtags_only")

    def test_region_never_infers_chinese_script(self):
        result = adapt_text("zh-CN", "漢字")
        self.assertEqual(result["language"]["declared_region"], "CN")
        self.assertIsNone(result["language"]["declared_script"])
        self.assertEqual(result["language"]["script_status"], "unknown_not_inferred")
        self.assertFalse(result["unicode_diagnostics"]["script_tag_inferred"])

    def test_unregistered_primary_and_script_fail_closed(self):
        with self.assertRaises(LanguageAdapterError) as caught:
            adapt_text("fr", "bonjour")
        self.assertEqual(caught.exception.code, "unregistered_language")
        with self.assertRaises(LanguageAdapterError) as caught:
            adapt_text("en-Cyrl", "hello")
        self.assertEqual(caught.exception.code, "unregistered_script")

    def test_invalid_or_unowned_tag_shapes_fail_closed(self):
        cases = {
            "": "invalid_text",
            "e": "invalid_language_tag",
            "en_US": "invalid_language_tag",
            "en--US": "unsupported_language_tag",
            "en-u-ca-gregory": "unsupported_language_tag",
            "x-private": "invalid_language_tag",
            "en-oxendict-oxendict": "invalid_language_tag",
        }
        for value, code in cases.items():
            with self.subTest(value=value):
                with self.assertRaises(LanguageAdapterError) as caught:
                    parse_language_tag(value)
                self.assertEqual(caught.exception.code, code)


class ExactIdentityAndSearchTests(unittest.TestCase):
    def test_exact_identity_preserves_all_verified_oracle_edge_characters(self):
        text = " cafe\u0301\u200b\ufeff\u00ad&@@@u0026 "
        result = adapt_text("it", text)
        self.assertEqual(result["source"]["exact_text"], text)
        self.assertEqual(
            result["source"]["exact_utf8_sha256"],
            hashlib.sha256(text.encode("utf-8")).hexdigest(),
        )
        self.assertEqual(result["source"]["exact_utf8_bytes"], len(text.encode("utf-8")))
        self.assertTrue(result["derived_search"]["nfc_changed_source"])
        self.assertTrue(result["derived_search"]["source_preserved"])
        self.assertEqual(result["derived_search"]["nfc_text"][0], " ")
        self.assertEqual(result["derived_search"]["nfc_text"][-1], " ")
        self.assertIn("&@@@u0026", result["derived_search"]["nfc_text"])
        self.assertEqual(
            result["unicode_diagnostics"]["format_codepoint_counts"],
            {"U+00AD": 1, "U+200B": 1, "U+FEFF": 1},
        )
        self.assertEqual(
            "".join(item["text"] for item in result["segmentation"]["segments"]),
            text,
        )

    def test_nfc_casefold_is_truthfully_lossy_and_never_replaces_source(self):
        result = adapt_text("en", "Straße")
        self.assertEqual(result["source"]["exact_text"], "Straße")
        self.assertEqual(result["derived_search"]["nfc_casefold_text"], "strasse")
        self.assertTrue(result["derived_search"]["lossy"])
        self.assertFalse(result["derived_search"]["reversible"])
        self.assertTrue(result["derived_search"]["casefold_changed_nfc"])
        self.assertFalse(result["derived_search"]["transliteration_generated"])

    def test_projection_is_deterministic_and_json_serializable(self):
        first = adapt_text("ja-Jpan", "珈琲・カフェ")
        second = adapt_text("ja-Jpan", "珈琲・カフェ")
        self.assertEqual(first, second)
        self.assertEqual(first["projection_digest"], second["projection_digest"])
        self.assertEqual(first["schema_version"], ADAPTER_RESULT_SCHEMA)
        self.assertIsInstance(json.dumps(first, ensure_ascii=False, sort_keys=True), str)
        self.assertEqual(first["derived_search"]["comparison_scope"], "same_adapter_identity_only")

    def test_invalid_utf8_surrogate_and_non_text_fail_closed(self):
        for value in ("broken\ud800", b"bytes", None):
            with self.subTest(value=repr(value)):
                with self.assertRaises(LanguageAdapterError) as caught:
                    adapt_text("en", value)
                self.assertIn(caught.exception.code, {"invalid_utf8", "invalid_text"})


class LanguagePolicyTests(unittest.TestCase):
    def assert_exact_round_trip(self, result, source):
        segments = result["segmentation"]["segments"]
        self.assertEqual("".join(item["text"] for item in segments), source)
        self.assertTrue(result["segmentation"]["round_trip_exact"])
        self.assertFalse(result["segmentation"]["word_count_available"])
        self.assertFalse(
            result["segmentation"]["universal_whitespace_token_rule_allowed"]
        )
        byte_cursor = 0
        for item in segments:
            self.assertEqual(item["start_utf8_byte"], byte_cursor)
            byte_cursor = item["end_utf8_byte"]
        self.assertEqual(byte_cursor, len(source.encode("utf-8")))

    def test_english_and_italian_keep_apostrophes_compounds_and_clitics_surface_only(self):
        cases = (
            ("en", "mother-in-law's book"),
            ("it", "dell'acqua porta-borsa"),
        )
        for language, text in cases:
            with self.subTest(language=language):
                result = adapt_text(language, text)
                self.assert_exact_round_trip(result, text)
                nonspace = [
                    item
                    for item in result["segmentation"]["segments"]
                    if item["kind"] == "orthographic_nonspace_span"
                ]
                self.assertEqual(len(nonspace), 2)
                self.assertIn("not_lemma_inflection_clitic_or_compound", nonspace[0]["interpretation"])
                for field in ("lemma_inferred", "inflection_inferred", "clitic_inferred"):
                    self.assertFalse(result["segmentation"][field])

    def test_vietnamese_spaces_are_not_promoted_to_word_boundaries(self):
        text = "áo dài  Việt Nam"
        result = adapt_text("vi", text)
        self.assert_exact_round_trip(result, text)
        spans = result["segmentation"]["segments"]
        self.assertEqual(
            [item["kind"] for item in spans],
            [
                "vietnamese_orthographic_span",
                "orthographic_whitespace",
                "vietnamese_orthographic_span",
                "orthographic_whitespace",
                "vietnamese_orthographic_span",
                "orthographic_whitespace",
                "vietnamese_orthographic_span",
            ],
        )
        self.assertTrue(
            all(
                "not_word" in item["interpretation"]
                for item in spans
                if item["kind"] == "vietnamese_orthographic_span"
            )
        )

    def test_korean_distinguishes_eojeol_from_unavailable_morpheme_analysis(self):
        text = "한국어를 배웁니다"
        result = adapt_text("ko-Kore", text)
        self.assert_exact_round_trip(result, text)
        nonspace = [
            item
            for item in result["segmentation"]["segments"]
            if item["kind"] == "eojeol_orthographic_span"
        ]
        self.assertEqual([item["text"] for item in nonspace], ["한국어를", "배웁니다"])
        self.assertTrue(all("not_morpheme_analysis" in item["interpretation"] for item in nonspace))
        self.assertFalse(result["segmentation"]["morpheme_inferred"])

    def test_japanese_and_chinese_are_whole_text_with_diagnostics_only(self):
        cases = (
            ("ja", "日本語 カタカナ ひらがな", {"han", "katakana", "hiragana"}),
            ("zh", "漢字 简体", {"han"}),
        )
        for language, text, buckets in cases:
            with self.subTest(language=language):
                result = adapt_text(language, text)
                self.assert_exact_round_trip(result, text)
                self.assertEqual(len(result["segmentation"]["segments"]), 1)
                self.assertEqual(result["segmentation"]["segments"][0]["kind"], "whole_text")
                observed = set(result["unicode_diagnostics"]["bucket_counts"])
                self.assertTrue(buckets.issubset(observed))
                self.assertFalse(result["unicode_diagnostics"]["declared_script_validated_from_text"])

    def test_every_core_adapter_has_positive_and_negative_fixture_behavior(self):
        positives = {
            "en": "coffee",
            "it": "caffè",
            "ja": "コーヒー",
            "zh": "咖啡",
            "vi": "cà phê",
            "ko": "커피",
        }
        for language, text in positives.items():
            with self.subTest(language=language):
                result = adapt_text(language, text)
                self.assertEqual(result["language"]["primary_language"], language)
                self.assertEqual(result["source"]["exact_text"], text)
                self.assertFalse(result["truth_boundary"]["lexical_analysis_claimed"])
        for language in CORE_LANGUAGES:
            with self.subTest(invalid=language):
                with self.assertRaises(LanguageAdapterError):
                    adapt_text(language, "bad\ud800")


class ExplicitVariantTests(unittest.TestCase):
    def test_no_variant_is_generated_and_explicit_evidence_is_preserved(self):
        plain = adapt_text("ja", "珈琲")
        self.assertEqual(plain["explicit_variants"], [])
        self.assertFalse(plain["variant_policy"]["generated_variants"])

        result = adapt_text(
            "ja",
            "珈琲",
            explicit_variants=[
                {
                    "text": "コーヒー",
                    "relation": "reading",
                    "evidence_id": "lexical-evidence:fixture:1",
                },
                {
                    "text": "kōhī",
                    "relation": "transliteration",
                    "evidence_id": "lexical-evidence:fixture:2",
                },
            ],
        )
        self.assertEqual(
            [item["relation"] for item in result["explicit_variants"]],
            ["reading", "transliteration"],
        )
        self.assertTrue(all(not item["inferred"] for item in result["explicit_variants"]))
        self.assertTrue(
            all(
                item["authority"] == "caller_supplied_explicit_evidence"
                for item in result["explicit_variants"]
            )
        )

    def test_lemma_morphology_and_clitic_hooks_require_explicit_evidence(self):
        result = adapt_text(
            "it",
            "dell'acqua",
            explicit_variants=[
                {
                    "text": "acqua",
                    "relation": "lemma",
                    "evidence_id": "lexical-evidence:human-reviewed:1",
                },
                {
                    "text": "dell'",
                    "relation": "clitic_form",
                    "evidence_id": "lexical-evidence:human-reviewed:2",
                },
            ],
        )
        self.assertEqual(len(result["explicit_variants"]), 2)
        self.assertFalse(result["segmentation"]["lemma_inferred"])
        self.assertFalse(result["segmentation"]["clitic_inferred"])

    def test_variant_contract_is_closed_evidenced_and_duplicate_safe(self):
        invalid = (
            [{"text": "x", "relation": "lemma"}],
            [{"text": "x", "relation": "guessed", "evidence_id": "ev:1"}],
            [{"text": "x", "relation": "lemma", "evidence_id": ""}],
            [{"text": "x", "relation": "lemma", "evidence_id": "ev:1", "extra": 1}],
            "not-a-record-list",
        )
        for value in invalid:
            with self.subTest(value=value):
                with self.assertRaises(LanguageAdapterError):
                    adapt_text("en", "x", explicit_variants=value)

        duplicate = {
            "text": "run",
            "relation": "lemma",
            "evidence_id": "ev:1",
        }
        with self.assertRaises(LanguageAdapterError) as caught:
            adapt_text("en", "running", explicit_variants=[duplicate, dict(duplicate)])
        self.assertEqual(caught.exception.code, "duplicate_variant")


if __name__ == "__main__":
    unittest.main()
