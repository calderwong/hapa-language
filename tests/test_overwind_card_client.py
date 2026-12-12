import copy
import tempfile
import traceback
import unittest

from hapa_language.card_plane import ORIGIN_NODE
from hapa_language.events import canonical_json
from hapa_language.overwind_card_client import (
    BATCH_PATH,
    BATCH_RESPONSE_SCHEMA,
    MAX_BATCH_EVENTS,
    OverwindCardClient,
    OverwindCardDeliveryError,
    TransportResponse,
)
from hapa_language.service import HapaLanguageService


TOKEN = "local-overwind-token"
ENDPOINT = "http://127.0.0.1:8788"


def accepted_receipt(event, position):
    return {
        "schema": "hapa.card.ingress-response.v1",
        "ok": True,
        "outcome": "accepted",
        "event_id": event["event_id"],
        "card_id": event["card_id"],
        "revision": event["revision"]["resulting"],
        "origin_ack": {
            "node": ORIGIN_NODE,
            "sequence": event["origin"]["sequence"],
        },
        "overwind_watermark": position,
        "ledger_position": position,
        "receipt_id": "receipt:" + event["event_id"],
        "event_digest": event["digests"]["event"],
        "durable": True,
        "authoritative_backend": "postgres",
        "http_status": 201,
    }


def duplicate_receipt(event, position):
    return {
        "schema": "hapa.card.ingress-response.v1",
        "ok": True,
        "outcome": "idempotent_duplicate",
        "event_id": event["event_id"],
        "card_id": event["card_id"],
        "revision": event["revision"]["resulting"],
        "ledger_position": position,
        "receipt_id": "receipt:" + event["event_id"],
        "durable": True,
        "authoritative_backend": "postgres",
        "http_status": 200,
    }


def batch_payload(results):
    counts = {}
    for result in results:
        outcome = result["outcome"]
        counts[outcome] = counts.get(outcome, 0) + 1
    return {
        "ok": True,
        "schema": BATCH_RESPONSE_SCHEMA,
        "outcome": "accepted",
        "input_count": len(results),
        "accepted_count": len(results),
        "failed_count": 0,
        "outcome_counts": dict(sorted(counts.items())),
        "results": results,
    }


def response_for(payload, *, status=200, content_type="application/json"):
    return TransportResponse(
        status_code=status,
        content_type=content_type,
        body=canonical_json(payload).encode("utf-8"),
    )


class OverwindCardClientTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._state = tempfile.TemporaryDirectory()
        service = HapaLanguageService(state_root=cls._state.name, sync_runtime=None)
        export = service.card_plane_export()["export"]
        cls.events = export["overwind_handoff"]["body"]["events"][:3]

    @classmethod
    def tearDownClass(cls):
        cls._state.cleanup()

    def test_exact_one_shot_request_and_validated_unimported_receipts(self):
        events = copy.deepcopy(self.events[:2])
        before = copy.deepcopy(events)
        captured = []

        def transport(method, url, headers, body, timeout):
            captured.append((method, url, dict(headers), body, timeout))
            results = [
                accepted_receipt(events[0], 41),
                duplicate_receipt(events[1], 42),
            ]
            return response_for(
                batch_payload(results),
                content_type="application/json; charset=utf-8",
            )

        client = OverwindCardClient(
            endpoint=ENDPOINT,
            token=TOKEN,
            transport=transport,
            timeout_seconds=3,
        )
        result = client.deliver_batch(events)

        self.assertEqual(len(captured), 1)
        method, url, headers, body, timeout = captured[0]
        self.assertEqual(method, "POST")
        self.assertEqual(url, ENDPOINT + BATCH_PATH)
        self.assertEqual(
            headers,
            {
                "Authorization": "Bearer " + TOKEN,
                "Content-Type": "application/json",
                "X-Hapa-Origin-Node": ORIGIN_NODE,
            },
        )
        self.assertEqual(
            body,
            canonical_json({"events": events}).encode("utf-8"),
        )
        self.assertEqual(timeout, 3.0)
        self.assertEqual(events, before)
        self.assertEqual(result["status"], "durable_receipts_validated_not_imported")
        self.assertEqual(
            result["outcome_counts"],
            {"accepted": 1, "idempotent_duplicate": 1},
        )
        self.assertFalse(result["local_outbox_mutation"])
        self.assertTrue(result["acknowledgement_import_required"])
        self.assertEqual(result["receipt_authenticity"], "not_cryptographically_verified")
        self.assertNotIn(TOKEN, canonical_json(result))
        self.assertNotIn(TOKEN, repr(client))

    def test_literal_ipv6_loopback_is_normalized_without_token_in_url(self):
        event = copy.deepcopy(self.events[0])
        observed = []

        def transport(method, url, headers, body, timeout):
            observed.append(url)
            return response_for(batch_payload([accepted_receipt(event, 1)]))

        result = OverwindCardClient(
            endpoint="http://[::1]:8788/",
            token=TOKEN,
            transport=transport,
        ).deliver_batch([event])
        self.assertTrue(result["ok"])
        self.assertEqual(observed, ["http://[::1]:8788" + BATCH_PATH])
        self.assertNotIn(TOKEN, observed[0])

    def test_nonliteral_or_decorated_endpoints_are_rejected_before_transport(self):
        invalid = [
            "http://localhost:8788",
            "http://127.0.0.2:8788",
            "https://127.0.0.1:8788",
            "http://127.0.0.1",
            "http://user:secret@127.0.0.1:8788",
            "http://127.0.0.1:8788/v1/cards/events/batch",
            "http://127.0.0.1:8788?token=bad",
            "http://127.0.0.1:8788#fragment",
        ]
        for endpoint in invalid:
            with self.subTest(endpoint=endpoint):
                with self.assertRaises(OverwindCardDeliveryError) as caught:
                    OverwindCardClient(
                        endpoint=endpoint,
                        token=TOKEN,
                        transport=lambda *_args: self.fail("transport called"),
                    )
                self.assertEqual(caught.exception.code, "invalid_endpoint")
                self.assertFalse(caught.exception.request_sent)
                self.assertTrue(caught.exception.automatic_retry_safe)
                self.assertNotIn(endpoint, str(caught.exception))

    def test_header_injection_tokens_are_rejected_without_echo(self):
        bad_token = "private-token\r\nX-Injected: yes"
        with self.assertRaises(OverwindCardDeliveryError) as caught:
            OverwindCardClient(
                endpoint=ENDPOINT,
                token=bad_token,
                transport=lambda *_args: self.fail("transport called"),
            )
        self.assertEqual(caught.exception.code, "invalid_token")
        self.assertNotIn(bad_token, str(caught.exception))
        self.assertFalse(caught.exception.request_sent)

    def test_local_event_failure_and_duplicate_sequence_never_submit(self):
        calls = []

        def transport(*args):
            calls.append(args)
            self.fail("transport called")

        client = OverwindCardClient(endpoint=ENDPOINT, token=TOKEN, transport=transport)
        invalid = copy.deepcopy(self.events[0])
        invalid["digests"]["event"] = "sha256:" + "0" * 64
        with self.assertRaises(OverwindCardDeliveryError) as caught:
            client.deliver_batch([invalid])
        self.assertEqual(caught.exception.code, "invalid_event")
        self.assertTrue(caught.exception.automatic_retry_safe)

        duplicate = copy.deepcopy(self.events[0])
        with self.assertRaises(OverwindCardDeliveryError) as caught:
            client.deliver_batch([self.events[0], duplicate])
        self.assertEqual(caught.exception.code, "duplicate_event")
        self.assertEqual(calls, [])

    def test_batch_count_is_bounded_before_transport(self):
        event = copy.deepcopy(self.events[0])
        with self.assertRaises(OverwindCardDeliveryError) as caught:
            OverwindCardClient(
                endpoint=ENDPOINT,
                token=TOKEN,
                transport=lambda *_args: self.fail("transport called"),
            ).deliver_batch([event] * (MAX_BATCH_EVENTS + 1))
        self.assertEqual(caught.exception.code, "invalid_events")
        self.assertFalse(caught.exception.request_sent)

    def test_transport_failure_is_ambiguous_safe_and_never_retried(self):
        calls = []

        def transport(*args):
            calls.append(args)
            raise RuntimeError("transport leaked " + TOKEN)

        client = OverwindCardClient(endpoint=ENDPOINT, token=TOKEN, transport=transport)
        with self.assertRaises(OverwindCardDeliveryError) as caught:
            client.deliver_batch([self.events[0]])
        error = caught.exception
        self.assertEqual(error.code, "ambiguous_transport_failure")
        self.assertTrue(error.request_sent)
        self.assertTrue(error.outcome_ambiguous)
        self.assertFalse(error.automatic_retry_safe)
        self.assertEqual(len(calls), 1)
        self.assertNotIn(TOKEN, str(error))
        rendered = "".join(
            traceback.format_exception(type(error), error, error.__traceback__)
        )
        self.assertNotIn(TOKEN, rendered)

    def test_http_207_partial_fails_closed_and_never_retries(self):
        calls = []
        partial = {
            "ok": False,
            "schema": BATCH_RESPONSE_SCHEMA,
            "outcome": "partial",
            "input_count": 2,
            "accepted_count": 1,
            "failed_count": 1,
            "outcome_counts": {"accepted": 1, "invalid_event": 1},
            "results": [],
        }

        def transport(*args):
            calls.append(args)
            return response_for(partial, status=207)

        client = OverwindCardClient(endpoint=ENDPOINT, token=TOKEN, transport=transport)
        with self.assertRaises(OverwindCardDeliveryError) as caught:
            client.deliver_batch(self.events[:2])
        self.assertEqual(caught.exception.code, "partial_delivery")
        self.assertEqual(caught.exception.http_status, 207)
        self.assertTrue(caught.exception.outcome_ambiguous)
        self.assertFalse(caught.exception.automatic_retry_safe)
        self.assertEqual(len(calls), 1)

    def test_malformed_or_duplicate_member_success_is_ambiguous(self):
        event = self.events[0]
        valid = canonical_json(batch_payload([accepted_receipt(event, 1)])).encode("utf-8")
        duplicate_member = valid.replace(b'"ok":true,', b'"ok":true,"ok":true,', 1)
        responses = [
            TransportResponse(200, "text/plain", valid),
            TransportResponse(200, "application/json", b"not-json"),
            TransportResponse(200, "application/json", duplicate_member),
        ]
        for response in responses:
            with self.subTest(response=response):
                calls = []

                def transport(*args):
                    calls.append(args)
                    return response

                client = OverwindCardClient(
                    endpoint=ENDPOINT,
                    token=TOKEN,
                    transport=transport,
                )
                with self.assertRaises(OverwindCardDeliveryError) as caught:
                    client.deliver_batch([event])
                self.assertTrue(caught.exception.outcome_ambiguous)
                self.assertFalse(caught.exception.automatic_retry_safe)
                self.assertEqual(len(calls), 1)

    def test_batch_summary_and_each_receipt_must_close_exactly(self):
        events = self.events[:2]
        valid_results = [
            accepted_receipt(events[0], 11),
            accepted_receipt(events[1], 12),
        ]
        cases = []

        extra_summary = batch_payload(copy.deepcopy(valid_results))
        extra_summary["extra"] = True
        cases.append(("invalid_batch_summary", extra_summary))

        wrong_counts = batch_payload(copy.deepcopy(valid_results))
        wrong_counts["outcome_counts"] = {"accepted": 1}
        cases.append(("invalid_outcome_counts", wrong_counts))

        wrong_binding = batch_payload(copy.deepcopy(valid_results))
        wrong_binding["results"][0]["event_digest"] = "sha256:" + "0" * 64
        cases.append(("invalid_receipt", wrong_binding))

        reordered = batch_payload(list(reversed(copy.deepcopy(valid_results))))
        cases.append(("invalid_receipt", reordered))

        repeated_position = batch_payload(copy.deepcopy(valid_results))
        repeated_position["results"][1]["overwind_watermark"] = 11
        repeated_position["results"][1]["ledger_position"] = 11
        cases.append(("non_unique_receipts", repeated_position))

        for expected_code, payload in cases:
            with self.subTest(expected_code=expected_code):
                client = OverwindCardClient(
                    endpoint=ENDPOINT,
                    token=TOKEN,
                    transport=lambda *_args, payload=payload: response_for(payload),
                )
                with self.assertRaises(OverwindCardDeliveryError) as caught:
                    client.deliver_batch(events)
                self.assertEqual(caught.exception.code, expected_code)
                self.assertTrue(caught.exception.outcome_ambiguous)

    def test_definitive_http_rejection_is_safe_and_contains_no_server_body(self):
        server_body = {"ok": False, "error": "unauthorized", "token": TOKEN}
        client = OverwindCardClient(
            endpoint=ENDPOINT,
            token=TOKEN,
            transport=lambda *_args: response_for(server_body, status=401),
        )
        with self.assertRaises(OverwindCardDeliveryError) as caught:
            client.deliver_batch([self.events[0]])
        error = caught.exception
        self.assertEqual(error.code, "http_rejected")
        self.assertEqual(error.http_status, 401)
        self.assertFalse(error.outcome_ambiguous)
        self.assertFalse(error.automatic_retry_safe)
        self.assertNotIn(TOKEN, str(error))
        self.assertNotIn("unauthorized", str(error))


if __name__ == "__main__":
    unittest.main()
