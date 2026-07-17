import io
import hashlib
import json
import os
import shutil
import tempfile
import unittest
from collections import namedtuple
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

from hapa_language.cli import main
from hapa_language.current_refresh_projection import (
    CurrentRefreshProjectionError,
    _gates,
    _spec_id,
    _specs,
    project_current_refresh,
)
from hapa_language.service import HapaLanguageService, ROUTE_INVENTORY, ServiceError
from hapa_language.wikidict_current_refresh import (
    PARTIAL_RECEIPT_SCHEMA,
    CurrentRefreshBuilder,
    _receipt_digest,
    capacity_preflight,
)
from hapa_language.events import canonical_json
from hapa_language.full_data_backup import FullDataBackupManager
from hapa_language.wikidict_lineage import (
    SnapshotLineageStore,
)
from tests.test_wikidict_current_refresh import acquire_fixture


ROOT = Path(__file__).resolve().parents[1]


def tree_bytes(root):
    rows = []
    for path in sorted(root.rglob("*")):
        relative = path.relative_to(root).as_posix()
        if path.is_symlink():
            rows.append((relative, "symlink", os.readlink(path)))
        elif path.is_file():
            rows.append((relative, "file", path.read_bytes()))
        else:
            rows.append((relative, "directory", None))
    return rows


def create_capacity(state):
    Usage = namedtuple("Usage", "total used free")
    with mock.patch(
        "hapa_language.wikidict_current_refresh.shutil.disk_usage",
        return_value=Usage(8_000_000_000_000, 6_700_000_000_000, 1_300_000_000_000),
    ), mock.patch(
        "hapa_language.wikidict_current_refresh._physical_memory_bytes",
        return_value=64_000_000_000,
    ), mock.patch(
        "hapa_language.wikidict_current_refresh._current_rss_bytes",
        return_value=100_000_000,
    ), mock.patch(
        "hapa_language.wikidict_current_refresh.os.cpu_count", return_value=16
    ), mock.patch(
        "hapa_language.wikidict_current_refresh._important_usage_capacity",
        return_value=(
            1_500_000_000_000,
            {"status": "measured", "provider": "fixture"},
        ),
    ):
        return capacity_preflight(state)


def invoke(state, *arguments):
    stdout = io.StringIO()
    stderr = io.StringIO()
    code = main(
        ["--state-root", str(state), *arguments],
        stdin=io.StringIO(""),
        stdout=stdout,
        stderr=stderr,
    )
    rendered = stdout.getvalue() or stderr.getvalue()
    return code, json.loads(rendered)


class CurrentRefreshProjectionTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name)
        self.state = self.root / "state"
        self.state.mkdir(mode=0o700)

    def tearDown(self):
        self.temporary.cleanup()

    def test_missing_projection_is_truthful_and_creates_nothing(self):
        before = tree_bytes(self.state)
        with mock.patch(
            "hapa_language.wikidict_current_refresh.capacity_preflight",
            side_effect=AssertionError("projection must not measure capacity"),
        ):
            value = project_current_refresh(self.state)
        self.assertEqual(tree_bytes(self.state), before)
        self.assertEqual(value["truth_status"], "current_debt")
        self.assertEqual(value["capacity"]["receipt_state"], "missing")
        self.assertEqual(value["acquisition"]["expected_records"], 24)
        self.assertEqual(value["acquisition"]["missing_records"], 24)
        self.assertEqual(value["snapshots"]["count"], 0)
        self.assertEqual(value["lineage"]["state"], "absent")
        self.assertFalse(value["state_mutated"])
        self.assertTrue(value["read_only"])
        self.assertFalse(value["network_used"])
        self.assertEqual(
            value["gates"]["build"]["reason_codes"],
            ["acquisition_closure_incomplete", "capacity_receipt_missing"],
        )

    def test_live_capacity_and_partial_progress_are_read_without_new_receipts(self):
        capacity = create_capacity(self.state)
        spec = next(item for item in _specs() if item.language == "en" and item.table == "page")
        partials = self.state / "wikidict-current-refresh" / "partials"
        partials.mkdir(mode=0o700)
        partial = partials / (_spec_id(spec) + ".partial")
        partial.write_bytes(b"partial-current-refresh")
        before = tree_bytes(self.state)
        measured = datetime.fromisoformat(capacity["measured_at"].replace("Z", "+00:00"))
        with mock.patch(
            "hapa_language.wikidict_current_refresh.capacity_preflight",
            side_effect=AssertionError("projection must not measure capacity"),
        ):
            first = project_current_refresh(
                self.state, at=measured + timedelta(seconds=1)
            )
            second = project_current_refresh(
                self.state, at=measured + timedelta(seconds=1)
            )
        self.assertEqual(first, second)
        self.assertEqual(tree_bytes(self.state), before)
        self.assertEqual(first["capacity"]["receipt_state"], "live")
        self.assertTrue(first["capacity"]["actionable"])
        self.assertEqual(first["acquisition"]["partial_records"], 1)
        self.assertEqual(first["acquisition"]["partial_bytes"], len(partial.read_bytes()))
        self.assertEqual(first["gates"]["acquisition"]["status"], "ready")
        self.assertEqual(
            len(
                list(
                    (self.state / "wikidict-current-refresh" / "capacity-receipts").glob(
                        "capacity-*.json"
                    )
                )
            ),
            1,
        )

    def test_resumed_partial_receipt_is_a_lower_bound_not_a_status_failure(self):
        spec = next(item for item in _specs() if item.language == "en" and item.table == "page")
        partials = self.state / "wikidict-current-refresh" / "partials"
        partials.mkdir(parents=True)
        partial = partials / (_spec_id(spec) + ".partial")
        prefix = b"prior"
        partial.write_bytes(prefix)
        receipt = {
            "schema": PARTIAL_RECEIPT_SCHEMA,
            "spec": spec.as_dict(),
            "observed_bytes": len(prefix),
            "observed_sha1": hashlib.sha1(prefix).hexdigest(),
            "observed_sha256": hashlib.sha256(prefix).hexdigest(),
            "verified": False,
            "queryable": False,
            "truth_state": "partial",
        }
        receipt["receipt_digest"] = _receipt_digest(receipt)
        partial.with_suffix(".partial.json").write_text(
            canonical_json(receipt) + "\n", encoding="utf-8"
        )
        with partial.open("ab") as stream:
            stream.write(b"-growing")
        value = project_current_refresh(self.state)
        self.assertEqual(value["acquisition"]["partial_bytes"], partial.stat().st_size)
        self.assertEqual(value["acquisition"]["partial_records"], 1)
        partial.write_bytes(b"x")
        with self.assertRaises(CurrentRefreshProjectionError) as truncated:
            project_current_refresh(self.state)
        self.assertEqual(truncated.exception.code, "acquisition_partial_invalid")

    def test_capacity_receipt_copied_to_another_root_is_nonactionable(self):
        capacity = create_capacity(self.state)
        other = self.root / "other-state"
        receipts = other / "wikidict-current-refresh" / "capacity-receipts"
        receipts.mkdir(parents=True)
        shutil.copy2(capacity["receipt_path"], receipts / Path(capacity["receipt_path"]).name)
        measured = datetime.fromisoformat(capacity["measured_at"].replace("Z", "+00:00"))
        value = project_current_refresh(other, at=measured + timedelta(seconds=1))
        self.assertEqual(value["capacity"]["receipt_state"], "wrong_target")
        self.assertFalse(value["capacity"]["actionable"])
        self.assertIn(
            "capacity_receipt_wrong_target",
            value["gates"]["acquisition"]["reason_codes"],
        )

    def test_shallow_production_inventory_never_satisfies_integrity_gates(self):
        gates = _gates(
            {"receipt_state": "live", "ok": True},
            {"complete": True},
            {
                "items": [
                    {
                        "synthetic_fixture": False,
                        "registration": {"receipt_bound": True},
                    }
                ]
            },
            {
                "state": "active",
                "current_snapshot_active": True,
                "previous_snapshot_id": "snapshot:previous",
                "previous_registration_state": "metadata_bound_shallow",
            },
        )
        self.assertEqual(gates["build"]["status"], "blocked")
        self.assertIn(
            "staged_snapshot_deep_verification_required",
            gates["build"]["reason_codes"],
        )
        self.assertIn(
            "active_snapshot_deep_verification_required",
            gates["activation"]["reason_codes"],
        )

    def test_staged_snapshot_inventory_is_receipt_bounded_and_read_only(self):
        _vault, receipts, _transport = acquire_fixture(self.state)
        built = CurrentRefreshBuilder(self.state).build(
            receipts, synthetic_fixture=True
        )
        before = tree_bytes(self.state)
        value = project_current_refresh(self.state)
        self.assertEqual(tree_bytes(self.state), before)
        self.assertEqual(value["snapshots"]["count"], 1)
        self.assertEqual(value["snapshots"]["synthetic_count"], 1)
        item = value["snapshots"]["items"][0]
        self.assertEqual(item["snapshot_id"], built["snapshot_id"])
        self.assertFalse(item["deep_database_verification_performed"])
        self.assertEqual(
            item["inventory_verification"],
            "receipt_and_content_address_and_size",
        )
        self.assertIn(
            "current_snapshot_not_staged",
            value["gates"]["activation"]["reason_codes"],
        )

    def test_lineage_active_and_previous_pointer_are_projected_without_recovery(self):
        _vault_a, receipts_a, _ = acquire_fixture(self.state, reverse=False)
        built_a = CurrentRefreshBuilder(self.state).build(
            receipts_a, synthetic_fixture=True
        )
        _vault_b, receipts_b, _ = acquire_fixture(self.state, reverse=True)
        built_b = CurrentRefreshBuilder(self.state).build(
            receipts_b, synthetic_fixture=True
        )
        snapshots = (
            self.state / "wikidict-current-refresh" / "snapshots" / "sha256"
        )
        directory_a = snapshots / built_a["semantic_digest"][:2] / built_a["semantic_digest"]
        directory_b = snapshots / built_b["semantic_digest"][:2] / built_b["semantic_digest"]
        lineage = SnapshotLineageStore(self.state)
        registration_a = lineage.register_current(directory_a)
        registration_b = lineage.register_current(directory_b)
        manager = FullDataBackupManager(
            self.state,
            reserve_bytes=0,
            capacity_control_root=self.root / "capacity-control",
        )
        backup = self.root / "projection-lineage-backup"
        manager.create(
            backup,
            operation_id="projection-lineage-proof",
            storage_intent="same_device",
            copy_strategy="byte_copy",
        )
        verification = manager.verify(backup)
        restore = manager.restore(
            backup, self.root / "projection-lineage-restore", offline=True
        )

        def proof(snapshot_id, _registration):
            return lineage.make_activation_safety_proof(
                snapshot_id, verification, restore
            )

        lineage.activate(
            built_a["snapshot_id"],
            reason_code="initial_verified_activation",
            safety_proof=proof(built_a["snapshot_id"], registration_a),
            expected_previous_snapshot_id=None,
        )
        active = lineage.activate(
            built_b["snapshot_id"],
            reason_code="verified_snapshot_refresh",
            safety_proof=proof(built_b["snapshot_id"], registration_b),
            expected_previous_snapshot_id=built_a["snapshot_id"],
        )
        before = tree_bytes(self.state)
        value = project_current_refresh(self.state)
        self.assertEqual(tree_bytes(self.state), before)
        self.assertEqual(value["lineage"]["state"], "active")
        self.assertEqual(value["lineage"]["active_snapshot_id"], active["snapshot_id"])
        self.assertEqual(
            value["lineage"]["previous_snapshot_id"], built_a["snapshot_id"]
        )
        self.assertEqual(
            value["lineage"]["active_registration_state"],
            "metadata_bound_shallow",
        )
        self.assertEqual(
            value["lineage"]["previous_registration_state"],
            "metadata_bound_shallow",
        )
        self.assertFalse(value["production_current_coverage_claimed"])
        self.assertEqual(value["gates"]["activation"]["status"], "blocked")

    def test_tampered_capacity_and_unsafe_partial_fail_closed(self):
        capacity = create_capacity(self.state)
        path = Path(capacity["receipt_path"])
        value = json.loads(path.read_text(encoding="utf-8"))
        value["immediately_free_bytes"] += 1
        path.write_text(json.dumps(value), encoding="utf-8")
        with self.assertRaises(CurrentRefreshProjectionError) as tampered:
            project_current_refresh(self.state)
        self.assertEqual(tampered.exception.code, "capacity_receipt_invalid")

        shutil.rmtree(self.state / "wikidict-current-refresh")
        partials = self.state / "wikidict-current-refresh" / "partials"
        partials.mkdir(parents=True)
        spec = _specs()[0]
        outside = self.root / "outside"
        outside.write_bytes(b"not managed")
        (partials / (_spec_id(spec) + ".partial")).symlink_to(outside)
        with self.assertRaises(CurrentRefreshProjectionError) as unsafe:
            project_current_refresh(self.state)
        self.assertEqual(unsafe.exception.code, "managed_file_unavailable")


class CurrentRefreshPublicSurfaceTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.state = Path(self.temporary.name) / "state"
        self.service = HapaLanguageService(data_root=ROOT / "data", state_root=self.state)

    def tearDown(self):
        self.temporary.cleanup()

    def test_service_cli_route_and_capability_are_equivalent(self):
        service_value = self.service.data_foundation_current_refresh()
        code, cli_value = invoke(self.state, "data", "current", "status")
        self.assertEqual(code, 0)
        self.assertEqual(cli_value, service_value)
        self.assertIn(
            ("GET", "/v1/data-foundation/current-refresh"),
            {(method, path) for method, path, *_rest in ROUTE_INVENTORY},
        )
        capability = self.service.capabilities()["capabilities"]["data_foundation"]
        self.assertEqual(capability["current_refresh"]["status"], "available_read_only")
        self.assertFalse(capability["current_refresh"]["mutation_surfaces_exposed"])

    def test_cli_on_an_empty_existing_root_creates_nothing(self):
        empty = Path(self.temporary.name) / "empty-state"
        empty.mkdir(mode=0o700)
        before = tree_bytes(empty)
        code, value = invoke(empty, "data", "current", "status")
        self.assertEqual(code, 0)
        self.assertEqual(value["truth_status"], "current_debt")
        self.assertEqual(tree_bytes(empty), before)

    def test_projection_errors_are_minimized_at_service_boundary(self):
        refresh = self.state / "wikidict-current-refresh"
        outside = Path(self.temporary.name) / "outside"
        outside.mkdir()
        refresh.symlink_to(outside, target_is_directory=True)
        with self.assertRaises(ServiceError) as caught:
            self.service.data_foundation_current_refresh()
        self.assertEqual(caught.exception.code, "managed_directory_unsafe")
        self.assertEqual(caught.exception.status, 503)
        self.assertNotIn(str(outside), caught.exception.message)


if __name__ == "__main__":
    unittest.main()
