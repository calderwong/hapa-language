import hashlib
import json
import tempfile
import unittest

from hapa_language.corpus import CorpusStore
from hapa_language.events import canonical_json
from hapa_language.hybrid_storage import (
    HOT_QUERY_SCHEMA,
    SEARCH_BATCH_SCHEMA,
    SEARCH_DOCUMENT_SCHEMA,
    SHADOW_BENCHMARK_SCHEMA,
    HybridStorageError,
    SearchProjectionScanner,
    build_hot_query_record,
    build_search_document,
    build_shadow_benchmark_receipt,
    elasticsearch_bulk_ndjson,
    encode_hot_query_record,
    validate_search_document,
)


SNAPSHOT_DIGEST = hashlib.sha256(b"sealed-fixture-snapshot").hexdigest()


def query_result(items=None):
    rows = list(items or [])
    basis = {
        "schema": "hapa.language.wikidict-query-result.v1",
        "snapshot_id": "fixture:snapshot:20260701",
        "snapshot_kind": "current_staged",
        "query": {
            "kind": "prefix_title",
            "language": "en",
            "target_language": "it",
            "prefix_utf8_hex": "7761",
            "limit": 25,
        },
        "items": rows,
        "next_cursor": None,
        "count": len(rows),
        "bounded": True,
        "network_required": False,
        "truth_boundary": "external_topic_identity_not_lexical_sense",
        "lexical_equivalence_claimed": False,
        "accepted_for_teaching": False,
    }
    return {**basis, "result_sha256": hashlib.sha256(canonical_json(basis).encode()).hexdigest()}


class HybridStorageTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.store = CorpusStore(self.temporary.name)
        self.addCleanup(self.store.close)

    def scanner(self):
        return SearchProjectionScanner(
            self.store,
            source_snapshot_id="fixture:snapshot:20260701",
            source_snapshot_sha256=SNAPSHOT_DIGEST,
        )

    def test_search_projection_is_namespace_bounded_deterministic_and_pageable(self):
        first = self.store.put_title("en", "Water")
        second = self.store.put_title("it", "Acqua")
        self.store.put_title("en", "Talk:Water", namespace=1)

        one = self.scanner().batch(limit=1)
        repeat = self.scanner().batch(limit=1)
        self.assertEqual(one, repeat)
        self.assertEqual(one["schema_version"], SEARCH_BATCH_SCHEMA)
        self.assertEqual(one["document_count"], 1)
        self.assertIsNotNone(one["next_after_title_id"])
        self.assertEqual(one["documents"][0]["schema_version"], SEARCH_DOCUMENT_SCHEMA)
        self.assertEqual(
            one["documents"][0]["truth_boundary"]["authoritative_store"],
            "hapa_language_sqlite",
        )
        two = self.scanner().batch(after_title_id=one["next_after_title_id"], limit=10)
        projected = {
            row["document_id"] for row in one["documents"] + two["documents"]
        }
        self.assertEqual(projected, {first["title_id"], second["title_id"]})
        self.assertIsNone(two["next_after_title_id"])

    def test_document_validation_rejects_ineligible_identity_and_tampering(self):
        title = self.store.put_title("en", "Water")
        connection = self.store.connect()
        try:
            row = dict(
                connection.execute(
                    "SELECT title_id,language,display_text,display_sha256,nfc_text,namespace "
                    "FROM titles WHERE title_id=?",
                    (title["title_id"],),
                ).fetchone()
            )
            aliases = [
                dict(alias)
                for alias in connection.execute(
                    "SELECT title_id,language,alias_kind,alias_text,alias_nfc,search_text "
                    "FROM title_aliases WHERE title_id=?",
                    (title["title_id"],),
                )
            ]
        finally:
            connection.close()
        document = build_search_document(
            row,
            aliases,
            source_snapshot_id="fixture:snapshot:20260701",
            source_snapshot_sha256=SNAPSHOT_DIGEST,
        )
        self.assertEqual(validate_search_document(document), document)
        tampered = json.loads(canonical_json(document))
        tampered["accepted_for_teaching"] = True
        with self.assertRaises(HybridStorageError):
            validate_search_document(tampered)
        row["namespace"] = 2
        with self.assertRaisesRegex(HybridStorageError, "namespace-zero"):
            build_search_document(
                row,
                aliases,
                source_snapshot_id="fixture:snapshot:20260701",
                source_snapshot_sha256=SNAPSHOT_DIGEST,
            )

    def test_elasticsearch_bulk_is_deterministic_and_contains_no_authority_upgrade(self):
        self.store.put_title("ja", "水")
        batch = self.scanner().batch(limit=10)
        first = elasticsearch_bulk_ndjson(batch, index_name="hapa-language-titles-v1")
        second = elasticsearch_bulk_ndjson(batch, index_name="hapa-language-titles-v1")
        self.assertEqual(first, second)
        lines = first.decode().splitlines()
        self.assertEqual(len(lines), 2)
        action = json.loads(lines[0])
        document = json.loads(lines[1])
        self.assertEqual(action["index"]["_id"], document["document_id"])
        self.assertEqual(document["truth_boundary"]["projection_role"], "rebuildable_search_only")
        self.assertFalse(document["truth_boundary"]["accepted_for_teaching"])
        tampered = json.loads(canonical_json(batch))
        tampered["document_count"] = 999
        with self.assertRaises(HybridStorageError):
            elasticsearch_bulk_ndjson(tampered, index_name="hapa-language-titles-v1")
        with self.assertRaises(HybridStorageError):
            elasticsearch_bulk_ndjson(batch, index_name="_unsafe")

    def test_hot_cache_record_is_bounded_expiring_and_digest_bound(self):
        result = query_result([{"identity": "row:water", "original_string": "water"}])
        record = build_hot_query_record(
            result, ttl_seconds=300, measured_at="2026-07-16T20:00:00.000Z"
        )
        self.assertEqual(record["schema_version"], HOT_QUERY_SCHEMA)
        self.assertEqual(record["expires_at"], "2026-07-16T20:05:00.000Z")
        self.assertTrue(record["cache_key"].startswith("hapa-language:v1:query:"))
        self.assertEqual(encode_hot_query_record(record), (canonical_json(record) + "\n").encode())
        tampered = json.loads(canonical_json(result))
        tampered["items"].append({"identity": "row:poison"})
        with self.assertRaisesRegex(HybridStorageError, "safe to cache|digest"):
            build_hot_query_record(tampered)
        weakened = json.loads(canonical_json(result))
        weakened["accepted_for_teaching"] = True
        weakened_basis = {key: value for key, value in weakened.items() if key != "result_sha256"}
        weakened["result_sha256"] = hashlib.sha256(
            canonical_json(weakened_basis).encode()
        ).hexdigest()
        with self.assertRaisesRegex(HybridStorageError, "safe to cache"):
            build_hot_query_record(weakened)

    def test_shadow_benchmark_requires_exact_parity_and_never_activates_routing(self):
        receipt = build_shadow_benchmark_receipt(
            [
                {
                    "sample_id": "prefix-water",
                    "query_kind": "prefix_title",
                    "sqlite_elapsed_ns": 900,
                    "search_elapsed_ns": 200,
                    "cache_elapsed_ns": 50,
                    "sqlite_ids": ["one", "two"],
                    "search_ids": ["one", "two"],
                    "cache_ids": ["one", "two"],
                },
                {
                    "sample_id": "prefix-home",
                    "query_kind": "prefix_title",
                    "sqlite_elapsed_ns": 1000,
                    "search_elapsed_ns": 250,
                    "cache_elapsed_ns": 60,
                    "sqlite_ids": ["three"],
                    "search_ids": ["three"],
                    "cache_ids": ["three"],
                },
            ],
            measured_at="2026-07-16T20:00:00.000Z",
        )
        self.assertEqual(receipt["schema_version"], SHADOW_BENCHMARK_SCHEMA)
        self.assertTrue(receipt["exact_result_parity"])
        self.assertEqual(
            receipt["serving_recommendation"],
            "hybrid_projection_eligible_after_operational_review",
        )
        self.assertTrue(receipt["authority"]["benchmark_does_not_activate_routing"])
        mismatch = build_shadow_benchmark_receipt(
            [
                {
                    "sample_id": "mismatch",
                    "query_kind": "exact_title",
                    "sqlite_elapsed_ns": 900,
                    "search_elapsed_ns": 100,
                    "sqlite_ids": ["canonical"],
                    "search_ids": ["different"],
                    "cache_ids": None,
                }
            ],
            measured_at="2026-07-16T20:00:00.000Z",
        )
        self.assertFalse(mismatch["exact_result_parity"])
        self.assertEqual(mismatch["serving_recommendation"], "retain_sqlite_serving_path")


if __name__ == "__main__":
    unittest.main()
