import http.client
import json
import tempfile
import threading
import unittest
from pathlib import Path

from hapa_language.api import create_server


class ApiContractTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.server = create_server(port=0, state_root=self.temporary.name)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.host = "127.0.0.1:%d" % self.server.bind_port
        self.bearer = "Bearer " + self.server.api_token

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=2)
        self.temporary.cleanup()

    def request(self, method, path, body=None, key=None):
        connection = http.client.HTTPConnection("127.0.0.1", self.server.bind_port, timeout=3)
        headers = {"Host": self.host, "Authorization": self.bearer}
        encoded = None
        if body is not None:
            encoded = json.dumps(body).encode("utf-8")
            headers["Content-Type"] = "application/json"
        if key is not None:
            headers["Idempotency-Key"] = key
        connection.request(method, path, body=encoded, headers=headers)
        response = connection.getresponse()
        payload = json.loads(response.read())
        connection.close()
        return response.status, payload

    def test_route_inventory_and_read_parity_preserve_truth(self):
        status, inventory = self.request("GET", "/v1/routes")
        self.assertEqual(status, 200)
        paths = {(item["method"], item["path"]) for item in inventory["routes"]}
        self.assertIn(("POST", "/v1/lessons/start"), paths)
        self.assertIn(("GET", "/v1/sync/status"), paths)
        self.assertIn(("GET", "/v1/sync/doctor"), paths)
        self.assertIn(("GET", "/v1/data-foundation/source-locks"), paths)
        self.assertIn(("GET", "/v1/data-foundation/hybrid-projection"), paths)
        self.assertIn(("GET", "/v1/data-foundation/capacity-reservations"), paths)
        for action in ("init", "select", "append", "verify", "inspect", "push", "pull"):
            self.assertIn(("POST", "/v1/sync/%s" % action), paths)
        source_locks = self.request("GET", "/v1/data-foundation/source-locks")
        self.assertEqual(source_locks[0], 200)
        self.assertTrue(source_locks[1]["read_only"])
        self.assertFalse(source_locks[1]["network_used"])
        self.assertFalse(source_locks[1]["state_mutated"])
        self.assertFalse(source_locks[1]["source_bytes_acquired"])
        self.assertFalse(source_locks[1]["human_authority_claimed"])
        hybrid = self.request("GET", "/v1/data-foundation/hybrid-projection")
        self.assertEqual(hybrid[0], 200)
        self.assertEqual(
            hybrid[1]["schema_version"],
            "hapa.language.hybrid-projection-status.v1",
        )
        self.assertEqual(
            hybrid[1]["authority"]["canonical_store"],
            "hapa_language_sqlite",
        )
        self.assertEqual(hybrid[1]["elasticsearch"]["status"], "not_built")
        self.assertFalse(hybrid[1]["network_used"])
        self.assertFalse(hybrid[1]["state_mutated"])
        self.assertFalse(hybrid[1]["alias_activation_performed"])
        capacity = self.request(
            "GET", "/v1/data-foundation/capacity-reservations"
        )
        self.assertEqual(capacity[0], 200)
        self.assertEqual(
            capacity[1]["schema"],
            "hapa.language.capacity-reservation-status.v1",
        )
        self.assertTrue(capacity[1]["paths_redacted"])
        self.assertTrue(capacity[1]["process_identities_redacted"])
        self.assertTrue(capacity[1]["idempotency_keys_redacted"])
        self.assertEqual(capacity[1]["queued_reservation_count"], 0)
        self.assertEqual(self.request("GET", "/v1/sources")[1]["count"], 23)
        graph = self.request("GET", "/v1/graph/C01")[1]
        self.assertEqual(graph["candidate_code"], "C01")
        self.assertTrue(graph["graph"]["objects"])
        card = self.request("GET", "/v1/cards/C01")[1]
        self.assertNotIn("accepted_for_teaching", card["card"]["validation_facets"])

    def test_voice_capability_is_ui_only_and_runtime_truth_remains_unknown(self):
        status, payload = self.request("GET", "/capabilities")
        self.assertEqual(status, 200)
        voice = payload["capabilities"]["voice_pronunciation"]
        self.assertTrue(voice["available"])
        self.assertEqual(voice["host"]["microphone_policy"], "available_same_origin")
        self.assertEqual(
            voice["browser_runtime"],
            {
                "media_recorder": "unknown_until_runtime",
                "microphone_permission": "unknown_until_runtime",
            },
        )
        self.assertEqual(voice["consent"], "explicit_per_attempt")
        self.assertEqual(voice["raw_audio"]["custody"], "browser_page_memory_only")
        self.assertEqual(voice["raw_audio"]["upload"], "unavailable")
        self.assertEqual(voice["raw_audio"]["storage"], "unavailable")
        self.assertEqual(voice["processing"]["cloud"], "none")
        self.assertEqual(voice["capture_api_route"], "none")
        self.assertFalse(
            any(item["path"].startswith("/v1/voice") for item in payload["routes"])
        )

    def test_card_plane_http_dry_runs_need_no_idempotency_key_and_write_nothing(self):
        stage_preview = self.request(
            "POST", "/v1/card-plane/stage", {"dry_run": True}
        )
        self.assertEqual(stage_preview[0], 200)
        self.assertTrue(stage_preview[1]["dry_run"])
        self.assertEqual(
            self.request("GET", "/v1/card-plane/status")[1]["event_count"], 0
        )
        self.assertEqual(
            self.request("POST", "/v1/card-plane/stage", {})[1]["error"]["code"],
            "idempotency_key_required",
        )

        staged = self.request(
            "POST", "/v1/card-plane/stage", {}, "api-card-plane-stage"
        )
        self.assertEqual(staged[0], 200)
        event = staged[1]["export"]["cards"][0]["event"]
        receipt = {
            "schema": "hapa.card.ingress-response.v1",
            "ok": True,
            "outcome": "accepted",
            "event_id": event["event_id"],
            "card_id": event["card_id"],
            "revision": event["revision"]["resulting"],
            "origin_ack": {
                "node": "hapa-language-node",
                "sequence": event["origin"]["sequence"],
            },
            "overwind_watermark": 1,
            "ledger_position": 1,
            "receipt_id": "receipt:" + event["event_id"],
            "event_digest": event["digests"]["event"],
            "durable": True,
            "authoritative_backend": "postgres",
            "http_status": 201,
        }
        acknowledge_preview = self.request(
            "POST",
            "/v1/card-plane/acknowledge",
            {"receipt": receipt, "dry_run": True},
        )
        self.assertEqual(acknowledge_preview[0], 200)
        self.assertTrue(acknowledge_preview[1]["dry_run"])
        self.assertEqual(
            self.request("GET", "/v1/card-plane/status")[1]["receipt_count"], 0
        )
        rejected = dict(receipt)
        rejected["durable"] = False
        for _attempt in range(2):
            response = self.request(
                "POST",
                "/v1/card-plane/acknowledge",
                {"receipt": rejected},
                "api-card-plane-rejection",
            )
            self.assertEqual(response[0], 409)
        self.assertEqual(
            self.request("GET", "/v1/card-plane/status")[1]["quarantine_count"],
            1,
        )
        different = dict(receipt)
        different["authoritative_backend"] = "sqlite"
        self.assertEqual(
            self.request(
                "POST",
                "/v1/card-plane/acknowledge",
                {"receipt": different},
                "api-card-plane-rejection",
            )[0],
            409,
        )
        self.assertEqual(
            self.request("GET", "/v1/card-plane/status")[1]["quarantine_count"],
            1,
        )

    def test_card_plane_delivery_eligibility_is_a_read_only_review_gate(self):
        card_plane_root = Path(self.temporary.name) / "card-plane"
        self.assertFalse(card_plane_root.exists())
        status, payload = self.request(
            "GET", "/v1/card-plane/delivery-eligibility"
        )
        self.assertEqual(status, 200)
        self.assertTrue(payload["ok"])
        self.assertEqual(payload["status"], "blocked")
        self.assertEqual(payload["reason_code"], "review_required")
        self.assertEqual(payload["eligible_event_count"], 0)
        self.assertFalse(payload["network_attempted"])
        self.assertFalse(payload["token_loaded"])
        self.assertFalse(payload["outbox_mutated"])
        self.assertFalse(card_plane_root.exists())

    def test_lesson_practice_progress_and_receipts_are_idempotent(self):
        command = {"card_id": "C01", "learner_id": "learner:local"}
        missing = self.request("POST", "/v1/lessons/start", command)
        self.assertEqual(missing[0], 400)
        first = self.request("POST", "/v1/lessons/start", command, "lesson-start-1")
        replay = self.request("POST", "/v1/lessons/start", command, "lesson-start-1")
        self.assertEqual(first[0], 200)
        self.assertFalse(first[1]["receipt"]["idempotent"])
        self.assertTrue(replay[1]["receipt"]["idempotent"])
        self.assertEqual(first[1]["receipt"]["event_id"], replay[1]["receipt"]["event_id"])
        conflict = self.request(
            "POST", "/v1/lessons/start", {"card_id": "C02"}, "lesson-start-1"
        )
        self.assertEqual(conflict[0], 409)

        practice = self.request(
            "POST",
            "/v1/practice",
            {"card_id": "C01", "mastery": {"recognition": {"value": 0.5}}},
            "practice-1",
        )
        self.assertEqual(practice[0], 200)
        self.assertEqual(practice[1]["practice"]["export_class"], "never")
        progress = self.request("GET", "/v1/progress")[1]["progress"]
        self.assertEqual(progress["practice_events"], 1)
        self.assertEqual(progress["truth_state"], "private_observation_not_pedagogical_proof")

    def test_contribution_is_proposal_only_and_separation_of_duties_holds(self):
        proposed = self.request(
            "POST",
            "/v1/contributions/propose",
            {
                "card_id": "C01",
                "author_id": "author-1",
                "proposal": {"text": "A scoped candidate example"},
            },
            "contribution-1",
        )
        self.assertEqual(proposed[0], 200)
        contribution = proposed[1]["contribution"]
        self.assertEqual(contribution["status"], "proposed")
        self.assertFalse(contribution["accepted_for_teaching"])
        self_review = self.request(
            "POST",
            "/v1/contributions/review",
            {
                "contribution_id": contribution["contribution_id"],
                "reviewer_id": "author-1",
                "decision": "accept",
            },
            "review-self",
        )
        self.assertEqual(self_review[0], 409)
        reviewed = self.request(
            "POST",
            "/v1/contributions/review",
            {
                "contribution_id": contribution["contribution_id"],
                "reviewer_id": "reviewer-2",
                "decision": "accept",
                "note": "Scoped proposal review only",
            },
            "review-independent",
        )
        self.assertEqual(reviewed[1]["contribution"]["status"], "reviewed_candidate")
        self.assertFalse(reviewed[1]["contribution"]["accepted_for_teaching"])

    def test_interchange_is_verify_only_and_capability_truth_is_explicit(self):
        exported = self.request("GET", "/v1/interchange/export")[1]
        verified = self.request(
            "POST",
            "/v1/interchange/import/verify",
            {"bundle": exported["bundle"], "dry_run": True},
        )
        self.assertEqual(verified[0], 200)
        self.assertEqual(verified[1]["status"], "verified_not_imported")
        self.assertEqual(self.request("GET", "/v1/events/verify")[1]["status"], "verified")
        sync = self.request("GET", "/v1/sync/status")[1]
        doctor = self.request("GET", "/v1/sync/doctor")[1]
        self.assertEqual(sync["available"], doctor["available"])
        self.assertFalse(sync["acknowledged"])
        self.assertIn(doctor["status"], {"available", "degraded", "unavailable"})
        backup = self.request("GET", "/v1/backup/status")[1]
        self.assertTrue(backup["available"])
        self.assertEqual(backup["status"], "available")
        self.assertEqual(backup["protection"], "plaintext-owner-selected-copy")

    def test_sync_api_is_protected_idempotent_and_runtime_truthful(self):
        doctor = self.request("GET", "/v1/sync/doctor")[1]
        missing_key = self.request(
            "POST",
            "/v1/sync/init",
            {"feed_id": "bundle:api-runtime", "feed_type": "bundle"},
        )
        self.assertEqual(missing_key[0], 400)
        self.assertEqual(missing_key[1]["error"]["code"], "idempotency_key_required")
        if doctor["available"]:
            command = {"feed_id": "bundle:api-runtime", "feed_type": "bundle"}
            first = self.request("POST", "/v1/sync/init", command, "api-sync-init")
            replay = self.request("POST", "/v1/sync/init", command, "api-sync-init")
            self.assertEqual(first[0], 200)
            self.assertEqual(first[1]["feed_key"], replay[1]["feed_key"])
            self.assertTrue(replay[1]["idempotent"])
            conflict = self.request(
                "POST",
                "/v1/sync/init",
                {"feed_id": "bundle:api-other", "feed_type": "bundle"},
                "api-sync-init",
            )
            self.assertEqual(conflict[0], 409)
            self.assertEqual(conflict[1]["error"]["code"], "idempotency_conflict")
            inspected = self.request(
                "POST", "/v1/sync/inspect", {"feed_id": "bundle:api-runtime"}
            )
            verified = self.request(
                "POST", "/v1/sync/verify", {"feed_id": "bundle:api-runtime"}
            )
            self.assertEqual(inspected[1]["feed_length"], 1)
            self.assertEqual(verified[1]["status"], "verified")
        else:
            unavailable = self.request(
                "POST",
                "/v1/sync/init",
                {"feed_id": "bundle:api-runtime", "feed_type": "bundle"},
                "api-sync-init",
            )
            self.assertEqual(unavailable[0], 503)
            self.assertNotIn(self.temporary.name, json.dumps(unavailable[1]))

    def test_backup_api_matches_service_receipts_and_safe_restore_boundary(self):
        routes = self.request("GET", "/v1/routes")[1]["routes"]
        route_pairs = {(item["method"], item["path"]) for item in routes}
        self.assertIn(("POST", "/v1/backup/create"), route_pairs)
        self.assertIn(("POST", "/v1/backup/verify"), route_pairs)
        self.assertIn(("POST", "/v1/backup/restore"), route_pairs)

        no_ack = self.request(
            "POST",
            "/v1/backup/create",
            {"acknowledge_private_plaintext": False},
            "backup-api-1",
        )
        self.assertEqual(no_ack[0], 400)
        self.assertEqual(no_ack[1]["error"]["code"], "backup_acknowledgement_required")

        command = {"acknowledge_private_plaintext": True}
        created = self.request(
            "POST", "/v1/backup/create", command, "backup-api-1"
        )
        replay = self.request(
            "POST", "/v1/backup/create", command, "backup-api-1"
        )
        self.assertEqual(created[0], 200)
        self.assertEqual(created[1]["path"], replay[1]["path"])
        self.assertFalse(created[1]["receipt"]["idempotent"])
        self.assertTrue(replay[1]["receipt"]["idempotent"])

        verified = self.request(
            "POST", "/v1/backup/verify", {"path": created[1]["path"]}
        )
        self.assertEqual(verified[0], 200)
        self.assertTrue(verified[1]["ok"])
        restore = self.request(
            "POST",
            "/v1/backup/restore",
            {"path": created[1]["path"], "dry_run": True},
        )
        self.assertEqual(restore[0], 200)
        self.assertEqual(restore[1]["status"], "verified_not_restored")
        self.assertEqual(restore[1]["truth_state"], "live_databases_unchanged")
        refused = self.request(
            "POST",
            "/v1/backup/restore",
            {"path": created[1]["path"], "dry_run": False},
        )
        self.assertEqual(refused[0], 400)
        self.assertEqual(refused[1]["error"]["code"], "dry_run_required")


if __name__ == "__main__":
    unittest.main()
