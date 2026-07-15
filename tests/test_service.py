import concurrent.futures
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from hapa_language.service import HapaLanguageService, ServiceError


ROOT = Path(__file__).resolve().parents[1]


class ServiceTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.service = HapaLanguageService(
            data_root=ROOT / "data", state_root=self.temporary.name
        )

    def tearDown(self):
        self.temporary.cleanup()

    def test_public_health_is_constant_and_status_is_truthful(self):
        first = self.service.health()
        first["status"] = "tampered"
        self.assertEqual(self.service.health()["status"], "ok")
        status = self.service.status()
        self.assertTrue(status["ok"])
        self.assertEqual(status["content"]["cards"], 10)
        self.assertEqual(status["content"]["sources"], 23)
        self.assertEqual(
            status["content"]["truth_state"],
            "candidate_not_accepted_for_teaching",
        )
        rendered = json.dumps(status)
        self.assertNotIn(self.temporary.name, rendered)

    def test_cards_bundle_graph_claims_and_sources_without_shared_mutation(self):
        listing = self.service.cards()
        self.assertEqual(listing["count"], 10)
        bundle = self.service.card("C01")
        self.assertTrue(bundle["graph"]["objects"])
        self.assertTrue(bundle["claims"]["claims"])
        self.assertTrue(bundle["sources"])
        bundle["card"]["validation_facets"].append("accepted_for_teaching")
        self.assertNotIn(
            "accepted_for_teaching", self.service.card("C01")["card"]["validation_facets"]
        )
        with self.assertRaises(ServiceError) as missing:
            self.service.card("C99")
        self.assertEqual(missing.exception.status, 404)

    def test_readiness_and_capabilities_match_the_implemented_surface(self):
        self.assertEqual(self.service.readiness()["status"], "ready")
        capabilities = self.service.capabilities()["capabilities"]
        self.assertEqual(capabilities["health"]["auth"], "public")
        self.assertEqual(capabilities["cards"]["status"], "available")
        voice = capabilities["voice_pronunciation"]
        self.assertTrue(voice["available"])
        self.assertEqual(voice["status"], "available_browser_ui_only")
        self.assertEqual(voice["surface"], "browser_ui_only")
        self.assertEqual(voice["host"]["microphone_policy"], "available_same_origin")
        self.assertEqual(voice["host"]["session_blob_playback"], "available")
        self.assertEqual(
            voice["browser_runtime"]["media_recorder"], "unknown_until_runtime"
        )
        self.assertEqual(
            voice["browser_runtime"]["microphone_permission"],
            "unknown_until_runtime",
        )
        self.assertEqual(voice["consent"], "explicit_per_attempt")
        self.assertEqual(voice["raw_audio"]["upload"], "unavailable")
        self.assertEqual(voice["raw_audio"]["storage"], "unavailable")
        self.assertEqual(voice["processing"]["cloud"], "none")
        self.assertEqual(voice["processing"]["transcription"], "none")
        self.assertEqual(voice["processing"]["speech_scoring"], "none")
        self.assertEqual(voice["capture_api_route"], "none")
        self.assertEqual(voice["coded_receipt_route"], "/v1/practice")
        sync = self.service.sync_status()
        self.assertEqual(
            capabilities["peer_sync"]["available"], sync["available"]
        )
        self.assertEqual(
            capabilities["peer_sync"]["status"],
            "available"
            if sync["available"]
            else sync.get("runtime_status", sync["status"]),
        )
        self.assertEqual(
            capabilities["peer_sync"]["surfaces"]["browser_ui"],
            "unavailable",
        )
        self.assertEqual(
            capabilities["peer_sync"]["packaging_boundary"],
            "sidecar_sources_and_lock_packaged_dependencies_external",
        )
        self.assertEqual(
            capabilities["peer_sync"]["dependency_install"],
            "required_for_peer_sync",
        )
        publication = capabilities["publication"]
        self.assertTrue(publication["available"])
        self.assertTrue(publication["queue"]["available"])
        self.assertEqual(
            publication["queue"]["status"],
            "available_local_unacknowledged_intent",
        )
        self.assertEqual(
            publication["push"]["available"],
            sync["available"],
        )
        self.assertEqual(capabilities["backup"]["status"], "available")
        self.assertEqual(
            capabilities["backup"]["restore_mode"],
            "verified_dry_run_only_while_service_is_live",
        )

    def test_explicitly_disabled_peer_runtime_keeps_local_readiness_truthful(self):
        with tempfile.TemporaryDirectory() as state:
            service = HapaLanguageService(
                data_root=ROOT / "data", state_root=state, sync_runtime=None
            )
            self.assertEqual(service.readiness()["status"], "ready")
            status = service.sync_status()
            self.assertFalse(status["available"])
            self.assertEqual(status["status"], "unavailable")
            capabilities = service.capabilities()["capabilities"]["peer_sync"]
            self.assertFalse(capabilities["available"])
            self.assertEqual(capabilities["surfaces"]["browser_ui"], "unavailable")
            all_capabilities = service.capabilities()["capabilities"]
            publication = all_capabilities["publication"]
            self.assertTrue(publication["available"])
            self.assertTrue(publication["queue"]["available"])
            self.assertFalse(publication["push"]["available"])
            self.assertEqual(publication["push"]["status"], "unavailable")
            self.assertEqual(
                publication["status"],
                "available_local_queue_push_unavailable",
            )
            routes = {
                item["path"]: item["status"] for item in service.routes()["routes"]
            }
            self.assertEqual(routes["/v1/sync/status"], "available")
            self.assertEqual(routes["/v1/sync/doctor"], "available")
            self.assertEqual(routes["/v1/sync/init"], "unavailable")

    def test_backup_idempotency_normalizes_adapter_defaults(self):
        created = self.service.backup_create(
            {"acknowledge_private_plaintext": True}, "backup-cross-adapter-1"
        )
        replay = self.service.backup_create(
            {
                "acknowledge_private_plaintext": True,
                "dry_run": False,
            },
            "backup-cross-adapter-1",
        )
        self.assertEqual(created["path"], replay["path"])
        self.assertFalse(created["receipt"]["idempotent"])
        self.assertTrue(replay["receipt"]["idempotent"])

    def test_backup_create_is_concurrent_and_crash_recoverable(self):
        command = {"acknowledge_private_plaintext": True}
        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as executor:
            results = list(
                executor.map(
                    lambda _index: self.service.backup_create(
                        command, "backup-concurrent-1"
                    ),
                    range(2),
                )
            )
        self.assertEqual({item["path"] for item in results}, {results[0]["path"]})
        self.assertEqual(
            sorted(item["receipt"]["idempotent"] for item in results),
            [False, True],
        )
        self.assertEqual(self.service.backup_status()["backup_count"], 1)

        external = Path(self.temporary.name) / "external" / "bundle"
        with mock.patch.object(
            self.service,
            "_mutate",
            side_effect=ServiceError("storage_unavailable", "forced", 503),
        ):
            with self.assertRaises(ServiceError):
                self.service.backup_create(
                    {
                        "destination": str(external),
                        "acknowledge_private_plaintext": True,
                    },
                    "backup-crash-recovery-1",
                )
        self.assertTrue(external.is_dir())
        recovered = self.service.backup_create(
            {
                "destination": str(external),
                "acknowledge_private_plaintext": True,
            },
            "backup-crash-recovery-1",
        )
        self.assertEqual(Path(recovered["path"]), external.resolve())
        self.assertFalse(recovered["receipt"]["idempotent"])

    def test_backup_invalid_key_dry_run_and_runtime_truth_fail_closed(self):
        with self.assertRaises(ServiceError) as invalid:
            self.service.backup_create(
                {"acknowledge_private_plaintext": True}, "x" * 129
            )
        self.assertEqual(invalid.exception.code, "invalid_idempotency_key")
        self.assertEqual(self.service.backup_status()["backup_count"], 0)

        with self.assertRaises(ServiceError) as impossible:
            self.service.backup_create(
                {
                    "destination": str(
                        self.service.storage.database_root / "not-a-backup"
                    ),
                    "dry_run": True,
                },
                "ignored-dry-run-key",
            )
        self.assertEqual(impossible.exception.code, "backup_error")

        unsafe_target = Path(self.temporary.name) / "unsafe-backup-target"
        unsafe_target.mkdir()
        os.symlink(unsafe_target, self.service.backup_manager.backup_root)
        status = self.service.backup_status()
        self.assertFalse(status["available"])
        self.assertEqual(status["reason"], "unsafe_backup_root")
        self.assertEqual(
            self.service.capabilities()["capabilities"]["backup"]["status"],
            "unavailable",
        )
        backup_routes = [
            item
            for item in self.service.routes()["routes"]
            if item["path"].startswith("/v1/backup/")
        ]
        self.assertTrue(backup_routes)
        self.assertTrue(all(item["status"] == "unavailable" for item in backup_routes))


if __name__ == "__main__":
    unittest.main()
