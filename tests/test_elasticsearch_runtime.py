import copy
import hashlib
import json
import tempfile
import threading
import unicodedata
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit

from hapa_language.elasticsearch_projection import (
    ProjectionTransportResponse,
    build_bulk_projection,
    build_eligible_inventory_receipt,
    build_full_corpus_projection,
    build_index_contract,
    build_index_document,
    build_rebuild_plan,
)
from hapa_language.elasticsearch_runtime import (
    ElasticsearchRuntimeError,
    ElasticsearchRuntimeReceiptStore,
    ElasticsearchShadowRuntime,
    LoopbackElasticsearchHttpTransport,
    build_alias_promotion_review,
    project_hybrid_runtime_status,
    validate_runtime_receipt,
)
from hapa_language.events import canonical_json
from hapa_language.hybrid_storage import build_search_document


def digest(value):
    return hashlib.sha256(value).hexdigest()


def search_source(language, text):
    raw = text
    nfc = unicodedata.normalize("NFC", raw)
    title_id = "urn:hapa:language:corpus:title:sha256:" + digest(
        (language + ":" + raw).encode("utf-8")
    )
    return build_search_document(
        {
            "title_id": title_id,
            "language": language,
            "display_text": raw,
            "display_sha256": digest(raw.encode("utf-8")),
            "nfc_text": nfc,
            "namespace": 0,
        },
        [],
        source_snapshot_id="urn:hapa:language:snapshot:fixture",
        source_snapshot_sha256=digest(b"snapshot"),
    )


def document(language, text):
    return build_index_document(
        search_source(language, text),
        namespace=0,
        eligibility="eligible_namespace_zero",
        rights={
            "status": "verified_local_sources",
            "license_identifier": "fixture-rights-only",
            "license_sha256": digest(b"fixture-rights"),
            "redistribution_allowed": True,
        },
    )


def projection_fixture():
    forms = {
        "en": "café",
        "it": "perché",
        "ja": "カタカナ",
        "zh": "漢字",
        "vi": "Tiếng Việt",
        "ko": "한글",
    }
    documents = sorted(
        [document(language, forms[language]) for language in forms],
        key=lambda item: item["document_id"],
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
    batches = [
        build_bulk_projection(
            documents[:1],
            index_name=plan["physical_index_name"],
        ),
        build_bulk_projection(
            documents[1:],
            index_name=plan["physical_index_name"],
        ),
    ]
    full = build_full_corpus_projection(
        batches,
        eligible_inventory_receipt=inventory,
    )
    return documents, plan, full


class MemoryElasticsearchTransport:
    def __init__(self, endpoint="http://127.0.0.1:19208"):
        self.endpoint = endpoint
        self.calls = []
        self.index_name = None
        self.mapping = None
        self.documents = {}
        self.alias_target = None
        self.mapping_drift = False

    @staticmethod
    def response(status, value):
        return ProjectionTransportResponse(
            status_code=status,
            content_type="application/json; charset=UTF-8",
            body=canonical_json(value).encode("utf-8"),
        )

    def __call__(self, method, url, headers, body, timeout):
        parsed = urlsplit(url)
        path = parsed.path + (("?" + parsed.query) if parsed.query else "")
        self.calls.append((method, path, dict(headers), bytes(body), timeout))
        if method == "PUT" and parsed.path.startswith("/hapa-language-search-v1-shadow-"):
            value = json.loads(body)
            self.index_name = parsed.path[1:]
            self.mapping = value["mappings"]
            return self.response(200, {"acknowledged": True})
        if method == "POST" and parsed.path.endswith("/_bulk"):
            lines = body.decode("utf-8").strip().splitlines()
            items = []
            for offset in range(0, len(lines), 2):
                action = json.loads(lines[offset])["create"]
                source = json.loads(lines[offset + 1])
                self.documents[action["_id"]] = source
                items.append({"create": {"_id": action["_id"], "status": 201}})
            return self.response(200, {"errors": False, "items": items})
        if method == "POST" and parsed.path.endswith("/_refresh"):
            return self.response(200, {"_shards": {"failed": 0, "successful": 1, "total": 1}})
        if method == "GET" and parsed.path == "/":
            return self.response(200, {"version": {"number": "8.19.17"}})
        if method == "GET" and parsed.path.endswith("/_mapping"):
            mapping = copy.deepcopy(self.mapping)
            if self.mapping_drift:
                mapping["dynamic"] = "runtime"
            return self.response(200, {self.index_name: {"mappings": mapping}})
        if method == "GET" and parsed.path.startswith("/_alias/"):
            if self.alias_target is None:
                return self.response(404, {"error": "alias missing", "status": 404})
            return self.response(
                200,
                {self.alias_target: {"aliases": {parsed.path.rsplit("/", 1)[-1]: {}}}},
            )
        if method == "POST" and parsed.path.endswith("/_search"):
            request = json.loads(body)
            ordered = sorted(self.documents)
            after = request.get("search_after")
            if after is not None:
                ordered = [value for value in ordered if value > after[0]]
            selected = ordered[: request["size"]]
            hits = [
                {
                    "_id": identity,
                    "_index": self.index_name,
                    "_source": {
                        "document_id": identity,
                        "language": self.documents[identity]["language"],
                        "source_snapshot_sha256": self.documents[identity][
                            "source_snapshot_sha256"
                        ],
                        "digests": {
                            "content_sha256": self.documents[identity]["digests"][
                                "content_sha256"
                            ]
                        },
                        "projection_sha256": self.documents[identity][
                            "projection_sha256"
                        ],
                    },
                    "sort": [identity],
                }
                for identity in selected
            ]
            return self.response(
                200,
                {
                    "hits": {
                        "total": {"relation": "eq", "value": len(self.documents)},
                        "hits": hits,
                    }
                },
            )
        raise AssertionError("unexpected request %s %s" % (method, path))


class ElasticsearchRuntimeTests(unittest.TestCase):
    def test_shadow_build_verifies_every_document_and_never_activates_alias(self):
        _documents, plan, full = projection_fixture()
        transport = MemoryElasticsearchTransport()
        runtime = ElasticsearchShadowRuntime(
            endpoint=transport.endpoint,
            transport=transport,
        )
        with tempfile.TemporaryDirectory() as temporary:
            store = ElasticsearchRuntimeReceiptStore(temporary, create=True)
            receipt = runtime.build_and_verify(
                plan,
                full,
                observed_at="2026-07-17T06:00:00.000Z",
                receipt_store=store,
            )
            self.assertEqual(receipt["status"], "ready_unactivated")
            self.assertEqual(receipt["observed_document_count"], 6)
            self.assertEqual(receipt["expected_language_counts"], receipt["observed_language_counts"])
            self.assertFalse(receipt["serving_activation_performed"])
            self.assertFalse(receipt["serving_activation_supported"])
            self.assertFalse(receipt["credentials_used"])
            self.assertEqual(validate_runtime_receipt(receipt), receipt)
            forged = copy.deepcopy(receipt)
            forged["observed_manifest_sha256"] = "0" * 64
            forged["receipt_sha256"] = digest(
                canonical_json(
                    {
                        key: value
                        for key, value in forged.items()
                        if key != "receipt_sha256"
                    }
                ).encode("utf-8")
            )
            with self.assertRaises(ElasticsearchRuntimeError):
                validate_runtime_receipt(forged)
            status = project_hybrid_runtime_status(temporary)
            self.assertTrue(status["ok"])
            self.assertEqual(status["elasticsearch"]["status"], "ready_unactivated")
            self.assertEqual(status["authority"]["canonical_store"], "hapa_language_sqlite")
            self.assertEqual(status["redis"]["authority"], False)
            self.assertFalse(status["alias_activation_performed"])
        paths = [path for _method, path, _headers, _body, _timeout in transport.calls]
        self.assertNotIn("/_aliases", paths)
        self.assertFalse(any(method != "GET" and "_alias" in path for method, path, *_ in transport.calls))

    def test_mapping_or_alias_drift_cannot_become_ready(self):
        _documents, plan, full = projection_fixture()
        transport = MemoryElasticsearchTransport()
        runtime = ElasticsearchShadowRuntime(endpoint=transport.endpoint, transport=transport)
        runtime.build_and_verify(plan, full)

        transport.mapping_drift = True
        mapping_drift = runtime.verify(plan, full)
        self.assertEqual(mapping_drift["status"], "incompatible")

        transport.mapping_drift = False
        transport.alias_target = "hapa-language-search-v1-unexpected"
        alias_drift = runtime.verify(plan, full)
        self.assertEqual(alias_drift["status"], "incompatible")

    def test_alias_review_requires_ready_backup_and_benchmark_but_cannot_execute(self):
        _documents, plan, full = projection_fixture()
        transport = MemoryElasticsearchTransport()
        runtime = ElasticsearchShadowRuntime(endpoint=transport.endpoint, transport=transport)
        receipt = runtime.build_and_verify(
            plan,
            full,
            observed_at="2026-07-17T06:00:00.000Z",
        )
        before = len(transport.calls)
        with self.assertRaises(ElasticsearchRuntimeError) as missing_evidence:
            build_alias_promotion_review(
                plan,
                receipt,
                reviewer_id="operator:fixture",
                reviewed_at="2026-07-17T06:05:00.000Z",
                decision="approve",
            )
        self.assertEqual(missing_evidence.exception.code, "digest_invalid")
        review = build_alias_promotion_review(
            plan,
            receipt,
            reviewer_id="operator:fixture",
            reviewed_at="2026-07-17T06:05:00.000Z",
            decision="approve",
            backup_receipt_sha256=digest(b"backup"),
            benchmark_receipt_sha256=digest(b"benchmark"),
        )
        self.assertTrue(review["review_approved"])
        self.assertFalse(review["execution_supported"])
        self.assertFalse(review["execution_performed"])
        self.assertTrue(review["review_does_not_change_card_truth"])
        self.assertFalse(review["accepted_for_teaching"])
        self.assertEqual(len(transport.calls), before)
        self.assertNotIn("event", canonical_json(review).lower())

    def test_plan_and_full_corpus_mismatch_fails_before_transport(self):
        documents, plan, _full = projection_fixture()
        inventory = build_eligible_inventory_receipt(
            documents,
            scan_started_at_beginning=True,
            scan_reached_terminal_cursor=True,
        )
        mismatched_full = build_full_corpus_projection(
            [
                build_bulk_projection(
                    documents[:2], index_name=plan["physical_index_name"]
                ),
                build_bulk_projection(
                    documents[2:], index_name=plan["physical_index_name"]
                ),
            ],
            eligible_inventory_receipt=inventory,
        )
        transport = MemoryElasticsearchTransport()
        runtime = ElasticsearchShadowRuntime(
            endpoint=transport.endpoint, transport=transport
        )
        with self.assertRaises(ElasticsearchRuntimeError) as raised:
            runtime.build_and_verify(plan, mismatched_full)
        self.assertEqual(raised.exception.code, "full_corpus_plan_mismatch")
        self.assertEqual(transport.calls, [])

    def test_receipt_inventory_quarantines_invalid_append_without_inference(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = ElasticsearchRuntimeReceiptStore(temporary, create=True).root
            (root / "forged.json").write_text("{}\n", encoding="utf-8")
            status = project_hybrid_runtime_status(temporary)
            self.assertFalse(status["ok"])
            self.assertEqual(status["truth_status"], "quarantined_receipt_inventory")
            self.assertEqual(status["elasticsearch"]["invalid_receipt_count"], 1)
            self.assertEqual(status["elasticsearch"]["status"], "not_built")

    def test_receipt_store_rejects_a_symlinked_internal_ancestor(self):
        with tempfile.TemporaryDirectory() as temporary:
            state = Path(temporary) / "state"
            outside = Path(temporary) / "outside"
            state.mkdir(mode=0o700)
            outside.mkdir(mode=0o700)
            (state / "hybrid-projections").symlink_to(
                outside, target_is_directory=True
            )
            with self.assertRaises(ElasticsearchRuntimeError) as raised:
                ElasticsearchRuntimeReceiptStore(state, create=True)
            self.assertEqual(raised.exception.code, "receipt_store_unsafe")
            self.assertEqual(list(outside.iterdir()), [])

    def test_http_transport_is_loopback_proxy_redirect_and_authority_closed(self):
        class Handler(BaseHTTPRequestHandler):
            def log_message(self, _format, *_args):
                return

            def do_GET(self):
                if self.path == "/redirect":
                    self.send_response(302)
                    self.send_header("Location", "http://example.com/")
                    self.send_header("Content-Type", "application/json")
                    self.end_headers()
                    self.wfile.write(b'{"redirect":true}')
                    return
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(b'{"ok":true}')

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        endpoint = "http://127.0.0.1:%d" % server.server_port
        try:
            transport = LoopbackElasticsearchHttpTransport(endpoint)
            response = transport("GET", endpoint + "/", {}, b"", 1.0)
            self.assertEqual(response.status_code, 200)
            redirected = transport("GET", endpoint + "/redirect", {}, b"", 1.0)
            self.assertEqual(redirected.status_code, 302)
            with self.assertRaises(ElasticsearchRuntimeError):
                transport("GET", "http://127.0.0.1:9/", {}, b"", 1.0)
            for header in ("Authorization", "Cookie", "X-Api-Key", "Host"):
                with self.assertRaises(ElasticsearchRuntimeError):
                    transport("GET", endpoint + "/", {header: "secret"}, b"", 1.0)
            self.assertNotIn("secret", repr(transport))
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=2)

    def test_real_loopback_http_transport_completes_only_the_shadow_lifecycle(self):
        _documents, plan, full = projection_fixture()
        memory = MemoryElasticsearchTransport()

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, _format, *_args):
                return

            def dispatch(self):
                length = int(self.headers.get("Content-Length", "0"))
                body = self.rfile.read(length) if length else b""
                response = memory(
                    self.command,
                    memory.endpoint + self.path,
                    {},
                    body,
                    1.0,
                )
                self.send_response(response.status_code)
                self.send_header("Content-Type", response.content_type)
                self.send_header("Content-Length", str(len(response.body)))
                self.end_headers()
                self.wfile.write(response.body)

            do_GET = dispatch
            do_POST = dispatch
            do_PUT = dispatch

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        memory.endpoint = "http://127.0.0.1:%d" % server.server_port
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            receipt = ElasticsearchShadowRuntime(
                endpoint=memory.endpoint
            ).build_and_verify(
                plan,
                full,
                observed_at="2026-07-17T06:00:00.000Z",
            )
            self.assertEqual(receipt["status"], "ready_unactivated")
            self.assertEqual(receipt["observed_document_count"], 6)
            self.assertFalse(receipt["serving_activation_performed"])
            self.assertFalse(
                any(
                    method != "GET" and "_alias" in path
                    for method, path, *_rest in memory.calls
                )
            )
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=2)


if __name__ == "__main__":
    unittest.main()
