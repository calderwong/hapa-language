import copy
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from hapa_language.auth import AuthManager, AuthorizationError
from hapa_language.events import GENESIS_DIGEST, create_event, validate_event
from hapa_language.storage import (
    PRIVATE_CANARY_PREFIX,
    PROHIBITED_PUBLIC_KEYS,
    Storage,
    StorageError,
    scan_public_payload,
)


def _private_event():
    return create_event(
        event_type="verification.private.recorded",
        event_id="urn:hapa:language:event:verification-private",
        aggregate_id="verification:private",
        aggregate_type="verification",
        aggregate_version=1,
        feed_id="verification:private-feed",
        feed_sequence=0,
        previous_digest=None,
        actor_id="verification:fixture",
        payload={
            "projection": {
                "object_id": "verification:private",
                "object_type": "verification",
                "version": 1,
                "operation": "upsert",
                "state": {"verified": True},
            },
            "raw_transcript": PRIVATE_CANARY_PREFIX + "ROLLBACK",
        },
        privacy_class="private_learner",
        export_class="never",
        occurred_at="2026-07-15T00:00:00.000Z",
    )


class VerificationSecurityTests(unittest.TestCase):
    def test_browser_session_revocation_fails_closed_with_exact_error(self):
        with tempfile.TemporaryDirectory() as temporary:
            clock = [1000.0]
            manager = AuthManager(
                Path(temporary),
                clock=lambda: clock[0],
                session_ttl_seconds=30,
            )
            bundle = manager.establish_local_ui_session(
                cookie_header=None,
                host_header="127.0.0.1:8893",
                origin_header="http://127.0.0.1:8893",
                fetch_site_header="same-origin",
                intent_header="first-party-ui-v1",
            )
            cookie = bundle.cookie.split(";", 1)[0]
            self.assertEqual(
                manager.authorize_browser(
                    cookie,
                    method="GET",
                    host_header="127.0.0.1:8893",
                    origin_header=None,
                ).session_id,
                bundle.session_id,
            )
            manager.revoke_session(cookie)
            with self.assertRaises(AuthorizationError) as caught:
                manager.authorize_browser(
                    cookie,
                    method="GET",
                    host_header="127.0.0.1:8893",
                    origin_header=None,
                )
            self.assertEqual(caught.exception.code, "session_revoked")
            self.assertEqual(caught.exception.status, 401)
            self.assertNotIn(bundle.session_id, json.dumps(caught.exception.as_dict()))

    def test_recursive_public_privacy_policy_covers_every_prohibited_key(self):
        observed = set()
        for key in sorted(PROHIBITED_PUBLIC_KEYS):
            rendered_key = key.upper()
            payload = {"safe": [{"nested": {rendered_key: "private-value"}}]}
            violations = scan_public_payload(payload)
            expected = "prohibited_private_field:payload.safe[0].nested.%s" % rendered_key
            self.assertIn(expected, violations)
            observed.add(rendered_key.casefold())
        self.assertEqual(observed, set(PROHIBITED_PUBLIC_KEYS))

        canary = scan_public_payload(
            {"safe": [{"nested": "prefix-" + PRIVATE_CANARY_PREFIX + "VALUE"}]}
        )
        self.assertEqual(canary, ("private_canary:payload.safe[0].nested",))
        self.assertEqual(
            scan_public_payload(
                {
                    "learner": "public role label",
                    "transcript_status": "not_collected",
                    "mastery_dimensions": ["recognition"],
                }
            ),
            (),
        )

    def test_event_tamper_mutations_emit_specific_nonsecret_diagnostics(self):
        original = _private_event()

        def mutate_payload(event):
            event["payload"]["projection"]["state"]["verified"] = False

        mutations = (
            ("payload", mutate_payload, {"payload_digest_mismatch", "event_digest_mismatch"}),
            (
                "digest",
                lambda event: event.__setitem__("digest", "f" * 64),
                {"event_digest_mismatch"},
            ),
            (
                "parent",
                lambda event: event.__setitem__("previous_digest", "e" * 64),
                {"event_digest_mismatch", "invalid_genesis_parent"},
            ),
            (
                "sequence_type",
                lambda event: event.__setitem__("feed_sequence", True),
                {"event_digest_mismatch", "invalid_feed_sequence"},
            ),
            (
                "privacy",
                lambda event: event.__setitem__("privacy_class", "unsupported"),
                {"event_digest_mismatch", "invalid_privacy_class"},
            ),
        )
        for name, mutate, expected in mutations:
            with self.subTest(mutation=name):
                event = copy.deepcopy(original)
                mutate(event)
                result = validate_event(
                    event,
                    expected_previous_digest=GENESIS_DIGEST,
                    expected_sequence=0,
                )
                self.assertFalse(result.ok)
                self.assertTrue(expected.issubset(set(result.errors)), result.errors)
                self.assertNotIn(PRIVATE_CANARY_PREFIX, json.dumps(result.errors))

    def test_projection_failpoint_rolls_back_event_and_allows_clean_retry(self):
        with tempfile.TemporaryDirectory() as temporary:
            store = Storage(temporary)
            event = _private_event()
            with mock.patch.object(
                Storage,
                "_apply_projection",
                side_effect=StorageError("verification_projection_failpoint"),
            ):
                with self.assertRaises(StorageError) as caught:
                    store.append_event("private", event)
            self.assertEqual(str(caught.exception), "verification_projection_failpoint")
            self.assertEqual(store.events("private"), [])
            self.assertIsNone(store.projection("private", "verification:private"))
            self.assertEqual(store.quarantine("private"), [])

            reopened = Storage(temporary)
            receipt = reopened.append_event("private", event)
            self.assertTrue(receipt.accepted, receipt.reason)
            self.assertFalse(receipt.idempotent)
            self.assertEqual(
                reopened.projection("private", "verification:private")["state"],
                {"verified": True},
            )


if __name__ == "__main__":
    unittest.main()
