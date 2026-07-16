import copy
import hashlib
import inspect
import json
import unittest
import unicodedata

from hapa_language.elasticsearch_projection import (
    INDEX_CONTRACT_SCHEMA,
    INDEX_DOCUMENT_SCHEMA,
    MAX_DOCUMENTS_PER_BULK,
    MAX_TRANSLITERATIONS_PER_DOCUMENT,
    REBUILD_PLAN_SCHEMA,
    SERVING_ALIAS,
    STATE_RECEIPT_SCHEMA,
    SUPPORTED_LANGUAGES,
    BulkProjection,
    ElasticsearchProjectionError,
    OneShotElasticsearchProjectionClient,
    ProjectionTransportResponse,
    assess_projection_state,
    build_bulk_projection,
    build_index_contract,
    build_index_document,
    build_rebuild_plan,
    validate_index_document,
)
from hapa_language.hybrid_storage import build_search_document


SNAPSHOT_ID = "fixture:snapshot:20260716"
SNAPSHOT_SHA256 = hashlib.sha256(b"six-language-snapshot").hexdigest()
LICENSE_SHA256 = hashlib.sha256(b"wikidict-cc0-license").hexdigest()


def digest(value):
    if isinstance(value, str):
        value = value.encode("utf-8")
    return hashlib.sha256(value).hexdigest()


def rights(redistribution_allowed=True):
    return {
        "status": "verified_local_sources",
        "license_identifier": "wikidict:cc0-1.0",
        "license_sha256": LICENSE_SHA256,
        "redistribution_allowed": redistribution_allowed,
    }


def source_document(language, raw, *, transliteration_alias=None):
    nfc = unicodedata.normalize("NFC", raw)
    aliases = []
    if transliteration_alias is not None:
        alias_nfc = unicodedata.normalize("NFC", transliteration_alias)
        aliases.append(
            {
                "title_id": "urn:hapa:test:%s:%s" % (language, digest(raw)[:16]),
                "language": language,
                "alias_kind": "transliteration",
                "alias_text": transliteration_alias,
                "alias_nfc": alias_nfc,
                "search_text": unicodedata.normalize(
                    "NFC", transliteration_alias.casefold()
                ),
            }
        )
    return build_search_document(
        {
            "title_id": "urn:hapa:test:%s:%s" % (language, digest(raw)[:16]),
            "language": language,
            "display_text": raw,
            "display_sha256": digest(raw),
            "nfc_text": nfc,
            "namespace": 0,
        },
        aliases,
        source_snapshot_id=SNAPSHOT_ID,
        source_snapshot_sha256=SNAPSHOT_SHA256,
    )


def transliteration(language, raw, *, pivot_language=None, ordinal=0):
    return {
        "language": language,
        "script": "Latn",
        "system": "direct-system-%d" % ordinal,
        "raw_text": raw,
        "nfc_text": unicodedata.normalize("NFC", raw),
        "source_sha256": digest(
            ("%s:%s:%d" % (language, raw, ordinal)).encode("utf-8")
        ),
        "explicit": True,
        "pivot_language": pivot_language,
    }


def projected(language, raw, *, transliteration_alias=None):
    source = source_document(
        language,
        raw,
        transliteration_alias=transliteration_alias,
    )
    transliterations = (
        [transliteration(language, transliteration_alias)]
        if transliteration_alias is not None
        else []
    )
    return build_index_document(
        source,
        namespace=0,
        eligibility="eligible_namespace_zero",
        rights=rights(),
        transliterations=transliterations,
    )


class ElasticsearchProjectionTests(unittest.TestCase):
    def six_documents(self):
        forms = {
            "en": "café",
            "it": "perché",
            "ja": "ｶﾀｶﾅ",
            "zh": "漢字",
            "vi": "Tiếng Việt",
            "ko": "한글",
        }
        return [projected(language, forms[language]) for language in SUPPORTED_LANGUAGES]

    def observation(self, plan):
        return {
            "available": True,
            "engine_major": 8,
            "policy_sha256": plan["policy_sha256"],
            "index_contract_sha256": plan["index_contract_sha256"],
            "source_snapshot_sha256": plan["source_snapshot_sha256"],
            "content_manifest_sha256": plan["content_manifest_sha256"],
            "indexed_document_count": plan["expected_document_count"],
            "failed_document_count": 0,
            "alias_target": "hapa-language-search-v1-old",
        }

    def test_contract_is_six_language_strict_plugin_free_and_form_preserving(self):
        first = build_index_contract()
        second = build_index_contract()
        self.assertEqual(first, second)
        self.assertEqual(first["schema_version"], INDEX_CONTRACT_SCHEMA)
        self.assertEqual(
            first["policy"]["supported_languages"],
            list(SUPPORTED_LANGUAGES),
        )
        self.assertEqual(
            first["policy"]["analysis_components"]["required_plugins"],
            [],
        )
        self.assertEqual(first["mappings"]["dynamic"], "strict")
        self.assertEqual(
            first["mappings"]["properties"]["aliases"]["dynamic"],
            "strict",
        )
        self.assertEqual(
            first["mappings"]["properties"]["transliterations"]["dynamic"],
            "strict",
        )
        analyzers = first["settings"]["analysis"]["analyzer"]
        for language in SUPPORTED_LANGUAGES:
            self.assertIn("hapa_%s" % language, analyzers)
        serialized = json.dumps(first, sort_keys=True)
        self.assertNotIn("asciifolding", serialized)
        self.assertEqual(
            first["mappings"]["properties"]["display_raw"]["type"],
            "keyword",
        )
        self.assertNotIn(
            "normalizer",
            first["mappings"]["properties"]["display_raw"],
        )

    def test_all_six_languages_preserve_exact_nfc_diacritics_and_width(self):
        documents = self.six_documents()
        self.assertEqual({item["language"] for item in documents}, set(SUPPORTED_LANGUAGES))
        for document in documents:
            self.assertEqual(validate_index_document(document), document)
            language = document["language"]
            self.assertEqual(
                document["search_fields"],
                {language: document["display_nfc"]},
            )
            self.assertEqual(document["schema_version"], INDEX_DOCUMENT_SCHEMA)
            self.assertFalse(document["truth"]["accepted_for_teaching"])
            self.assertEqual(document["truth"]["numeric_namespace"], 0)
        by_language = {item["language"]: item for item in documents}
        self.assertEqual(by_language["vi"]["display_raw"], "Tiếng Việt")
        self.assertEqual(by_language["it"]["display_raw"], "perché")
        self.assertEqual(by_language["ja"]["display_raw"], "ｶﾀｶﾅ")
        self.assertEqual(by_language["ja"]["display_nfc"], "ｶﾀｶﾅ")
        self.assertNotEqual(
            unicodedata.normalize("NFKC", by_language["ja"]["display_raw"]),
            by_language["ja"]["display_raw"],
        )

    def test_transliteration_is_explicit_direct_and_never_english_pivoted(self):
        source = source_document("ja", "コンピューター", transliteration_alias="konpyūtā")
        direct = build_index_document(
            source,
            namespace=0,
            eligibility="eligible_namespace_zero",
            rights=rights(),
            transliterations=[transliteration("ja", "konpyūtā")],
        )
        projected_form = direct["transliterations"][0]
        self.assertTrue(projected_form["explicit"])
        self.assertIsNone(projected_form["pivot_language"])
        self.assertEqual(
            projected_form["derivation"],
            "direct_explicit_from_source_form",
        )
        with self.assertRaisesRegex(ElasticsearchProjectionError, "no pivot"):
            build_index_document(
                source,
                namespace=0,
                eligibility="eligible_namespace_zero",
                rights=rights(),
                transliterations=[
                    transliteration("ja", "konpyūtā", pivot_language="en")
                ],
            )
        with self.assertRaisesRegex(
            ElasticsearchProjectionError,
            "explicit provenance",
        ):
            build_index_document(
                source,
                namespace=0,
                eligibility="eligible_namespace_zero",
                rights=rights(),
            )

    def test_namespace_eligibility_and_rights_fail_closed(self):
        source = source_document("en", "water")
        with self.assertRaises(ElasticsearchProjectionError) as namespace_error:
            build_index_document(
                source,
                namespace=1,
                eligibility="eligible_namespace_zero",
                rights=rights(),
            )
        self.assertEqual(namespace_error.exception.code, "search_ineligible")
        with self.assertRaises(ElasticsearchProjectionError):
            build_index_document(
                source,
                namespace=0,
                eligibility="unknown_namespace",
                rights=rights(),
            )
        with self.assertRaises(ElasticsearchProjectionError):
            build_index_document(
                source,
                namespace=0,
                eligibility="eligible_namespace_zero",
                rights=rights(redistribution_allowed=False),
            )

    def test_document_transliteration_and_bulk_bounds_are_enforced(self):
        source = source_document("ja", "水")
        too_many = [
            transliteration("ja", "mizu-%d" % index, ordinal=index)
            for index in range(MAX_TRANSLITERATIONS_PER_DOCUMENT + 1)
        ]
        with self.assertRaises(ElasticsearchProjectionError) as bound_error:
            build_index_document(
                source,
                namespace=0,
                eligibility="eligible_namespace_zero",
                rights=rights(),
                transliterations=too_many,
            )
        self.assertEqual(bound_error.exception.code, "transliterations_unbounded")
        document = projected("en", "bounded")
        with self.assertRaises(ElasticsearchProjectionError) as bulk_error:
            build_bulk_projection(
                [document] * (MAX_DOCUMENTS_PER_BULK + 1),
                index_name="hapa-language-search-v1-test",
            )
        self.assertEqual(bulk_error.exception.code, "bulk_unbounded")
        with self.assertRaises(ElasticsearchProjectionError):
            build_bulk_projection([document], index_name=SERVING_ALIAS)

    def test_bulk_is_sorted_deterministic_and_digest_bound(self):
        documents = self.six_documents()
        first = build_bulk_projection(
            list(reversed(documents)),
            index_name="hapa-language-search-v1-fixture",
        )
        second = build_bulk_projection(
            documents,
            index_name="hapa-language-search-v1-fixture",
        )
        self.assertEqual(first, second)
        self.assertFalse(first.receipt["serving_activation"])
        lines = first.body.decode("utf-8").splitlines()
        ids = [json.loads(lines[index])["create"]["_id"] for index in range(0, len(lines), 2)]
        self.assertEqual(ids, sorted(ids))
        tampered = copy.deepcopy(documents[0])
        tampered["display_raw"] += "-changed"
        with self.assertRaises(ElasticsearchProjectionError) as drift:
            build_bulk_projection(
                [tampered],
                index_name="hapa-language-search-v1-fixture",
            )
        self.assertIn(drift.exception.code, {"document_invalid", "document_drift"})

    def test_contract_drift_is_rejected_before_projection(self):
        contract = build_index_contract()
        drifted = copy.deepcopy(contract)
        drifted["settings"]["analysis"]["analyzer"]["hapa_vi"]["filter"].append(
            "asciifolding"
        )
        with self.assertRaises(ElasticsearchProjectionError) as error:
            build_index_document(
                source_document("vi", "Tiếng Việt"),
                namespace=0,
                eligibility="eligible_namespace_zero",
                rights=rights(),
                index_contract=drifted,
            )
        self.assertEqual(error.exception.code, "contract_drift")

    def test_rebuild_plan_is_deterministic_atomic_and_unactivated(self):
        documents = self.six_documents()
        first = build_rebuild_plan(
            list(reversed(documents)),
            current_index_name="hapa-language-search-v1-old",
        )
        second = build_rebuild_plan(
            documents,
            current_index_name="hapa-language-search-v1-old",
        )
        self.assertEqual(first, second)
        self.assertEqual(first["schema_version"], REBUILD_PLAN_SCHEMA)
        self.assertEqual(first["status"], "planned_not_executed")
        self.assertFalse(first["serving_active"])
        self.assertEqual(first["create_request"]["body"]["aliases"], {})
        cutover = first["atomic_alias_cutover"]
        self.assertEqual(cutover["path"], "/_aliases")
        self.assertTrue(cutover["single_atomic_request"])
        self.assertTrue(cutover["operator_review_required"])
        self.assertFalse(cutover["projection_transport_permitted"])
        self.assertEqual(
            cutover["body"]["actions"][0],
            {
                "remove": {
                    "alias": SERVING_ALIAS,
                    "index": "hapa-language-search-v1-old",
                }
            },
        )
        self.assertEqual(
            cutover["body"]["actions"][1]["add"]["index"],
            first["physical_index_name"],
        )

    def test_projection_states_are_typed_and_digest_bound(self):
        plan = build_rebuild_plan([projected("en", "water")])
        exact = self.observation(plan)
        ready = assess_projection_state(plan, exact)
        self.assertEqual(ready["schema_version"], STATE_RECEIPT_SCHEMA)
        self.assertEqual(ready["state"], "ready_unactivated")
        self.assertEqual(ready, assess_projection_state(plan, exact))

        unavailable = copy.deepcopy(exact)
        unavailable["available"] = False
        self.assertEqual(
            assess_projection_state(plan, unavailable)["state"],
            "unavailable",
        )
        incompatible = copy.deepcopy(exact)
        incompatible["engine_major"] = 9
        self.assertEqual(
            assess_projection_state(plan, incompatible)["state"],
            "incompatible",
        )
        stale = copy.deepcopy(exact)
        stale["content_manifest_sha256"] = "0" * 64
        self.assertEqual(assess_projection_state(plan, stale)["state"], "stale")
        partial = copy.deepcopy(exact)
        partial["indexed_document_count"] = 0
        self.assertEqual(
            assess_projection_state(plan, partial)["state"],
            "partial",
        )
        activated = copy.deepcopy(exact)
        activated["alias_target"] = plan["physical_index_name"]
        activated_receipt = assess_projection_state(plan, activated)
        self.assertEqual(activated_receipt["state"], "incompatible")
        self.assertTrue(activated_receipt["planned_index_serving"])
        self.assertFalse(activated_receipt["serving_activation_performed"])

    def test_one_shot_transport_uses_no_credentials_and_cannot_activate_serving(self):
        captured = []

        def transport(method, url, headers, body, timeout):
            captured.append((method, url, dict(headers), body, timeout))
            return ProjectionTransportResponse(
                status_code=200,
                content_type="application/json; charset=utf-8",
                body=b'{"acknowledged":true}',
            )

        plan = build_rebuild_plan([projected("en", "local-only")])
        client = OneShotElasticsearchProjectionClient(
            endpoint="http://127.0.0.1:9200",
            transport=transport,
        )
        receipt = client.create_once(plan)
        self.assertEqual(receipt["status"], "accepted_unactivated")
        self.assertFalse(receipt["serving_activation"])
        self.assertFalse(receipt["credentials_used"])
        self.assertEqual(len(captured), 1)
        method, url, headers, _body, _timeout = captured[0]
        self.assertEqual(method, "PUT")
        self.assertTrue(url.startswith("http://127.0.0.1:9200/"))
        self.assertNotIn("/_aliases", url)
        lowered = {name.lower() for name in headers}
        self.assertNotIn("authorization", lowered)
        self.assertNotIn("cookie", lowered)
        self.assertNotIn(
            "token",
            inspect.signature(OneShotElasticsearchProjectionClient).parameters,
        )
        with self.assertRaises(ElasticsearchProjectionError) as consumed:
            client.create_once(plan)
        self.assertEqual(consumed.exception.code, "one_shot_consumed")
        with self.assertRaises(ElasticsearchProjectionError):
            OneShotElasticsearchProjectionClient(
                endpoint="https://example.com:9200",
                transport=transport,
            )

    def test_one_shot_bulk_success_and_partial_failure_are_explicit(self):
        document = projected("ko", "배움")
        bulk = build_bulk_projection(
            [document],
            index_name="hapa-language-search-v1-bulk",
        )

        def success(method, url, headers, body, timeout):
            return ProjectionTransportResponse(
                status_code=200,
                content_type="application/json",
                body=b'{"errors":false,"items":[{"create":{"status":201}}]}',
            )

        receipt = OneShotElasticsearchProjectionClient(
            endpoint="http://[::1]:9200",
            transport=success,
        ).bulk_once(bulk)
        self.assertEqual(
            receipt["projection_state"],
            "partial_pending_exact_verification",
        )

        def partial(method, url, headers, body, timeout):
            return ProjectionTransportResponse(
                status_code=200,
                content_type="application/json",
                body=b'{"errors":true,"items":[{"create":{"status":409}}]}',
            )

        with self.assertRaises(ElasticsearchProjectionError) as error:
            OneShotElasticsearchProjectionClient(
                endpoint="http://127.0.0.1:9200",
                transport=partial,
            ).bulk_once(bulk)
        self.assertEqual(error.exception.code, "bulk_response_partial")
        self.assertEqual(error.exception.state, "partial")
        self.assertTrue(error.exception.request_sent)
        self.assertTrue(error.exception.outcome_ambiguous)

    def test_transport_failure_is_one_attempt_ambiguous_and_secret_safe(self):
        calls = []
        secret = "do-not-echo-this-value"

        def unavailable(method, url, headers, body, timeout):
            calls.append(1)
            raise RuntimeError(secret)

        plan = build_rebuild_plan([projected("it", "segreto")])
        with self.assertRaises(ElasticsearchProjectionError) as error:
            OneShotElasticsearchProjectionClient(
                endpoint="http://127.0.0.1:9200",
                transport=unavailable,
            ).create_once(plan)
        self.assertEqual(calls, [1])
        self.assertEqual(error.exception.state, "unavailable")
        self.assertTrue(error.exception.request_sent)
        self.assertTrue(error.exception.outcome_ambiguous)
        self.assertFalse(error.exception.automatic_retry_safe)
        self.assertNotIn(secret, str(error.exception))

    def test_exact_rebuild_digest_is_locked(self):
        plan = build_rebuild_plan(
            self.six_documents(),
            current_index_name="hapa-language-search-v1-old",
        )
        self.assertEqual(
            plan["plan_sha256"],
            "24c52a0b994b6e101ed53ad9509653170573bf5a5c23303433e5b81d900f6d49",
        )


if __name__ == "__main__":
    unittest.main()
