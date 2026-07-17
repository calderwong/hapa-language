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
    FullCorpusProjection,
    OneShotElasticsearchProjectionClient,
    ProjectionTransportResponse,
    assess_projection_state,
    build_bulk_projection,
    build_eligible_inventory_receipt,
    build_full_corpus_projection,
    build_index_contract,
    build_index_document,
    build_rebuild_plan,
    validate_index_document,
)
from hapa_language.events import canonical_json
from hapa_language.hybrid_storage import build_search_document


SNAPSHOT_ID = "fixture:snapshot:20260716"
SNAPSHOT_SHA256 = hashlib.sha256(b"six-language-snapshot").hexdigest()
LICENSE_SHA256 = hashlib.sha256(b"wikidict-cc0-license").hexdigest()


def digest(value):
    if isinstance(value, str):
        value = value.encode("utf-8")
    return hashlib.sha256(value).hexdigest()


def rebind_bulk_body(bulk, body):
    receipt = copy.deepcopy(bulk.receipt)
    receipt["request"]["body_bytes"] = len(body)
    receipt["request"]["body_sha256"] = digest(body)
    basis = {
        key: value for key, value in receipt.items() if key != "receipt_sha256"
    }
    receipt["receipt_sha256"] = digest(canonical_json(basis))
    return BulkProjection(body=body, receipt=receipt)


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

    def observation(self, plan, full_corpus=None):
        if full_corpus is None:
            content_sha256 = plan["content_manifest_sha256"]
            document_count = plan["expected_document_count"]
        else:
            content_sha256 = full_corpus.closure["document_manifest_sha256"]
            document_count = full_corpus.closure[
                "total_eligible_document_count"
            ]
        return {
            "available": True,
            "engine_major": 8,
            "policy_sha256": plan["policy_sha256"],
            "index_contract_sha256": plan["index_contract_sha256"],
            "source_snapshot_sha256": plan["source_snapshot_sha256"],
            "content_manifest_sha256": content_sha256,
            "indexed_document_count": document_count,
            "failed_document_count": 0,
            "alias_target": plan["expected_current_index_name"],
        }

    def full_corpus_fixture(self):
        documents = sorted(
            self.six_documents(),
            key=lambda document: document["document_id"],
        )
        inventory = build_eligible_inventory_receipt(
            documents,
            scan_started_at_beginning=True,
            scan_reached_terminal_cursor=True,
        )
        plan = build_rebuild_plan(
            [documents[0]],
            eligible_inventory_receipt=inventory,
        )
        physical_index = plan["physical_index_name"]
        first = build_bulk_projection(
            [documents[0]],
            index_name=physical_index,
        )
        remainder = build_bulk_projection(
            documents[1:],
            index_name=physical_index,
        )
        full_corpus = build_full_corpus_projection(
            [first, remainder],
            eligible_inventory_receipt=inventory,
        )
        return documents, plan, inventory, full_corpus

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
                index_name="hapa-language-search-v1-shadow-test",
            )
        self.assertEqual(bulk_error.exception.code, "bulk_unbounded")
        with self.assertRaises(ElasticsearchProjectionError):
            build_bulk_projection([document], index_name=SERVING_ALIAS)
        with self.assertRaises(ElasticsearchProjectionError):
            build_bulk_projection(
                [document],
                index_name="hapa-language-search-v1-not-shadow",
            )
        with self.assertRaises(ElasticsearchProjectionError):
            build_rebuild_plan(
                [document],
                serving_alias="hapa-language-search-v1-shadow-alias",
            )

    def test_bulk_is_sorted_deterministic_and_digest_bound(self):
        documents = self.six_documents()
        first = build_bulk_projection(
            list(reversed(documents)),
            index_name="hapa-language-search-v1-shadow-fixture",
        )
        second = build_bulk_projection(
            documents,
            index_name="hapa-language-search-v1-shadow-fixture",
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
                index_name="hapa-language-search-v1-shadow-fixture",
            )
        self.assertIn(drift.exception.code, {"document_invalid", "document_drift"})

    def test_forged_recomputed_bulk_receipts_cannot_bypass_create_only_shadow_gate(self):
        document = projected("en", "audit-target")
        bulk = build_bulk_projection(
            [document],
            index_name="hapa-language-search-v1-shadow-audit",
        )
        document_line = canonical_json(document).encode("utf-8")
        physical_index = bulk.receipt["index_name"]
        action_variants = {
            "delete-serving-alias": {
                "delete": {"_id": document["document_id"], "_index": SERVING_ALIAS}
            },
            "index-serving-alias": {
                "index": {"_id": document["document_id"], "_index": SERVING_ALIAS}
            },
            "update-shadow-index": {
                "update": {
                    "_id": document["document_id"],
                    "_index": physical_index,
                }
            },
            "create-serving-alias": {
                "create": {
                    "_id": document["document_id"],
                    "_index": SERVING_ALIAS,
                }
            },
            "create-extra-routing": {
                "create": {
                    "_id": document["document_id"],
                    "_index": physical_index,
                    "routing": "escape",
                }
            },
        }
        calls = []

        def must_not_run(method, url, headers, body, timeout):
            calls.append((method, url))
            raise AssertionError("transport must not receive forged bulk")

        for label, action in action_variants.items():
            with self.subTest(label=label):
                forged_body = (
                    canonical_json(action).encode("utf-8")
                    + b"\n"
                    + document_line
                    + b"\n"
                )
                forged = rebind_bulk_body(bulk, forged_body)
                with self.assertRaises(ElasticsearchProjectionError) as error:
                    OneShotElasticsearchProjectionClient(
                        endpoint="http://127.0.0.1:9200",
                        transport=must_not_run,
                    ).bulk_once(forged)
                self.assertIn(
                    error.exception.code,
                    {"bulk_action_forbidden", "bulk_invalid", "index_invalid"},
                )
        valid_elasticsearch_delete_body = (
            canonical_json(action_variants["delete-serving-alias"]).encode("utf-8")
            + b"\n"
        )
        forged_delete = rebind_bulk_body(
            bulk,
            valid_elasticsearch_delete_body,
        )
        with self.assertRaises(ElasticsearchProjectionError):
            OneShotElasticsearchProjectionClient(
                endpoint="http://127.0.0.1:9200",
                transport=must_not_run,
            ).bulk_once(forged_delete)

        forged_alias_target = rebind_bulk_body(
            bulk,
            valid_elasticsearch_delete_body,
        )
        forged_alias_target.receipt["index_name"] = SERVING_ALIAS
        forged_alias_target.receipt["request"][
            "path"
        ] = "/%s/_bulk?refresh=false" % SERVING_ALIAS
        alias_basis = {
            key: value
            for key, value in forged_alias_target.receipt.items()
            if key != "receipt_sha256"
        }
        forged_alias_target.receipt["receipt_sha256"] = digest(
            canonical_json(alias_basis)
        )
        with self.assertRaises(ElasticsearchProjectionError):
            OneShotElasticsearchProjectionClient(
                endpoint="http://127.0.0.1:9200",
                transport=must_not_run,
            ).bulk_once(forged_alias_target)
        noncanonical_action = json.dumps(
            {
                "create": {
                    "_id": document["document_id"],
                    "_index": physical_index,
                }
            },
            sort_keys=True,
        ).encode("utf-8")
        noncanonical = rebind_bulk_body(
            bulk,
            noncanonical_action + b"\n" + document_line + b"\n",
        )
        with self.assertRaises(ElasticsearchProjectionError):
            OneShotElasticsearchProjectionClient(
                endpoint="http://127.0.0.1:9200",
                transport=must_not_run,
            ).bulk_once(noncanonical)

        tampered_document = copy.deepcopy(document)
        tampered_document["truth"]["accepted_for_teaching"] = True
        action_line = bulk.body.splitlines()[0]
        tampered = rebind_bulk_body(
            bulk,
            action_line
            + b"\n"
            + canonical_json(tampered_document).encode("utf-8")
            + b"\n",
        )
        with self.assertRaises(ElasticsearchProjectionError):
            OneShotElasticsearchProjectionClient(
                endpoint="http://127.0.0.1:9200",
                transport=must_not_run,
            ).bulk_once(tampered)

        two_documents = sorted(
            [projected("it", "ordine"), projected("en", "order")],
            key=lambda item: item["document_id"],
        )
        ordered = build_bulk_projection(
            two_documents,
            index_name="hapa-language-search-v1-shadow-order-audit",
        )
        lines = ordered.body.splitlines()
        reordered_body = b"\n".join(lines[2:4] + lines[0:2]) + b"\n"
        reordered = rebind_bulk_body(ordered, reordered_body)
        with self.assertRaises(ElasticsearchProjectionError):
            OneShotElasticsearchProjectionClient(
                endpoint="http://127.0.0.1:9200",
                transport=must_not_run,
            ).bulk_once(reordered)
        with self.assertRaises(ElasticsearchProjectionError) as no_capability:
            OneShotElasticsearchProjectionClient(
                endpoint="http://127.0.0.1:9200",
                transport=must_not_run,
            )._send_once(operation="bulk")
        self.assertEqual(no_capability.exception.code, "operation_invalid")
        self.assertEqual(calls, [])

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
        self.assertEqual(
            first["status"],
            "bounded_batch_planned_not_full_corpus",
        )
        self.assertEqual(first["projection_scope"], "bounded_batch_only")
        self.assertTrue(first["full_corpus_readiness_requires_closure"])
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
        _documents, plan, inventory, full_corpus = self.full_corpus_fixture()
        self.assertEqual(
            plan["content_manifest_sha256"],
            inventory["document_manifest_sha256"],
        )
        self.assertEqual(
            plan["eligible_inventory_receipt_sha256"],
            inventory["receipt_sha256"],
        )
        self.assertEqual(plan["expected_document_count"], 6)
        self.assertEqual(plan["bounded_batch_document_count"], 1)
        self.assertEqual(
            plan["projection_scope"],
            "bounded_batch_bound_to_terminal_inventory",
        )
        self.assertEqual(
            plan["status"],
            "bounded_batch_planned_against_full_inventory",
        )
        self.assertEqual(
            plan["physical_index_name"],
            "hapa-language-search-v1-shadow-%s-%s"
            % (
                plan["source_snapshot_sha256"][:12],
                inventory["document_manifest_sha256"][:12],
            ),
        )
        bounded_only = self.observation(plan)
        not_ready = assess_projection_state(plan, bounded_only)
        self.assertEqual(not_ready["state"], "partial")
        self.assertEqual(
            not_ready["corpus_completeness"],
            "unproven_bounded_batch_only",
        )
        self.assertIsNone(not_ready["full_corpus_closure_sha256"])

        exact = self.observation(plan, full_corpus)
        ready = assess_projection_state(
            plan,
            exact,
            full_corpus_projection=full_corpus,
        )
        self.assertEqual(ready["schema_version"], STATE_RECEIPT_SCHEMA)
        self.assertEqual(ready["state"], "ready_unactivated")
        self.assertEqual(
            ready["corpus_completeness"],
            "terminal_inventory_and_all_batches_closed",
        )
        self.assertEqual(
            ready,
            assess_projection_state(
                plan,
                exact,
                full_corpus_projection=full_corpus,
            ),
        )

        unavailable = copy.deepcopy(exact)
        unavailable["available"] = False
        self.assertEqual(
            assess_projection_state(
                plan,
                unavailable,
                full_corpus_projection=full_corpus,
            )["state"],
            "unavailable",
        )
        incompatible = copy.deepcopy(exact)
        incompatible["engine_major"] = 9
        self.assertEqual(
            assess_projection_state(
                plan,
                incompatible,
                full_corpus_projection=full_corpus,
            )["state"],
            "incompatible",
        )
        stale = copy.deepcopy(exact)
        stale["content_manifest_sha256"] = "0" * 64
        self.assertEqual(
            assess_projection_state(
                plan,
                stale,
                full_corpus_projection=full_corpus,
            )["state"],
            "stale",
        )
        partial = copy.deepcopy(exact)
        partial["indexed_document_count"] = 0
        self.assertEqual(
            assess_projection_state(
                plan,
                partial,
                full_corpus_projection=full_corpus,
            )["state"],
            "partial",
        )
        activated = copy.deepcopy(exact)
        activated["alias_target"] = plan["physical_index_name"]
        activated_receipt = assess_projection_state(
            plan,
            activated,
            full_corpus_projection=full_corpus,
        )
        self.assertEqual(activated_receipt["state"], "incompatible")
        self.assertTrue(activated_receipt["planned_index_serving"])
        self.assertFalse(activated_receipt["serving_activation_performed"])

        unexpected_alias = copy.deepcopy(exact)
        unexpected_alias["alias_target"] = "hapa-language-search-v1-unexpected"
        self.assertEqual(
            assess_projection_state(
                plan,
                unexpected_alias,
                full_corpus_projection=full_corpus,
            )["state"],
            "incompatible",
        )

    def test_full_corpus_inventory_and_batch_closure_fail_closed(self):
        documents = sorted(
            self.six_documents(),
            key=lambda document: document["document_id"],
        )
        with self.assertRaises(ElasticsearchProjectionError) as incomplete_scan:
            build_eligible_inventory_receipt(
                documents,
                scan_started_at_beginning=True,
                scan_reached_terminal_cursor=False,
            )
        self.assertEqual(incomplete_scan.exception.code, "inventory_incomplete")
        with self.assertRaises(ElasticsearchProjectionError) as missing_language:
            build_eligible_inventory_receipt(
                [
                    document
                    for document in documents
                    if document["language"] != "ko"
                ],
                scan_started_at_beginning=True,
                scan_reached_terminal_cursor=True,
            )
        self.assertEqual(
            missing_language.exception.code,
            "inventory_languages_incomplete",
        )

        inventory = build_eligible_inventory_receipt(
            documents,
            scan_started_at_beginning=True,
            scan_reached_terminal_cursor=True,
        )
        plan = build_rebuild_plan(
            [documents[0]],
            eligible_inventory_receipt=inventory,
        )
        incomplete_bulk = build_bulk_projection(
            documents[:-1],
            index_name=plan["physical_index_name"],
        )
        with self.assertRaises(ElasticsearchProjectionError) as incomplete:
            build_full_corpus_projection(
                [incomplete_bulk],
                eligible_inventory_receipt=inventory,
            )
        self.assertEqual(incomplete.exception.code, "full_corpus_incomplete")

        _documents, plan, _inventory, full_corpus = self.full_corpus_fixture()
        tampered = copy.deepcopy(full_corpus.closure)
        tampered["all_eligible_documents_closed"] = False
        forged_closure = FullCorpusProjection(
            batches=full_corpus.batches,
            closure=tampered,
        )
        with self.assertRaises(ElasticsearchProjectionError):
            assess_projection_state(
                plan,
                self.observation(plan, full_corpus),
                full_corpus_projection=forged_closure,
            )

    def test_total_corpus_completeness_is_separate_from_500_document_batches(self):
        documents = sorted(
            [
                projected(
                    SUPPORTED_LANGUAGES[index % len(SUPPORTED_LANGUAGES)],
                    "full-corpus-%04d-%s"
                    % (
                        index,
                        SUPPORTED_LANGUAGES[index % len(SUPPORTED_LANGUAGES)],
                    ),
                )
                for index in range(MAX_DOCUMENTS_PER_BULK + 1)
            ],
            key=lambda document: document["document_id"],
        )
        inventory = build_eligible_inventory_receipt(
            documents,
            scan_started_at_beginning=True,
            scan_reached_terminal_cursor=True,
        )
        plan = build_rebuild_plan(
            [documents[0]],
            eligible_inventory_receipt=inventory,
        )
        physical_index = plan["physical_index_name"]
        batches = [
            build_bulk_projection(
                [documents[0]],
                index_name=physical_index,
            ),
            build_bulk_projection(
                documents[1:MAX_DOCUMENTS_PER_BULK],
                index_name=physical_index,
            ),
            build_bulk_projection(
                documents[MAX_DOCUMENTS_PER_BULK:],
                index_name=physical_index,
            ),
        ]
        full_corpus = build_full_corpus_projection(
            batches,
            eligible_inventory_receipt=inventory,
        )
        self.assertEqual(
            full_corpus.closure["total_eligible_document_count"],
            MAX_DOCUMENTS_PER_BULK + 1,
        )
        self.assertEqual(
            full_corpus.closure["batch_document_limit"],
            MAX_DOCUMENTS_PER_BULK,
        )
        self.assertTrue(
            all(
                batch.receipt["document_count"] <= MAX_DOCUMENTS_PER_BULK
                for batch in full_corpus.batches
            )
        )
        without_closure = assess_projection_state(
            plan,
            self.observation(plan),
        )
        self.assertEqual(without_closure["state"], "partial")
        with_closure = assess_projection_state(
            plan,
            self.observation(plan, full_corpus),
            full_corpus_projection=full_corpus,
        )
        self.assertEqual(with_closure["state"], "ready_unactivated")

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
            index_name="hapa-language-search-v1-shadow-bulk",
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
            "8d282290fe6e1992c5625ffaaf68986e539854f88688800d9fcfccb0427c9714",
        )


if __name__ == "__main__":
    unittest.main()
