import argparse
import hashlib
import json
import shlex
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from hapa_language import NODE_ID, ORIGIN_NAMESPACE, __version__
from hapa_language.cli import _parser
from hapa_language.constants import DEFAULT_PORT
from hapa_language.service import HapaLanguageService, ROUTE_INVENTORY


ROOT = Path(__file__).resolve().parents[1]
TOP_LEVEL_FIELDS = {
    "schema_version",
    "node_type",
    "node_id",
    "display_name",
    "description",
    "version",
    "status",
    "origin_namespace",
    "repository",
    "board_id",
    "default_port",
    "default_url",
    "auth_type",
    "launch_config",
    "runtime",
    "endpoints",
    "cli",
    "surfaces",
    "capabilities",
    "parity",
    "connectivity",
    "publication_boundary",
    "truth",
    "docs",
    "verification",
}
SURFACE_STATES = {
    "verified",
    "verified_bounded",
    "intentionally_not_exposed",
    "adapter_specific",
}
EXCEPTION_IDS = {
    "voice_raw_capture",
    "transfer_trajectory_controls",
    "peer_sync_transport_controls",
    "learning_intelligence_authoring_controls",
    "direct_contribution_review",
    "event_interchange_operator_controls",
    "card_plane_receipt_import",
    "backup_restore_operator_controls",
    "managed_lifecycle_controls",
    "session_exchange_adapter",
    "cli_orchestration_wrappers",
    "documentation_reader",
}


def load_manifest():
    return json.loads((ROOT / "hapa-node.json").read_text(encoding="utf-8"))


def cli_leaf_commands():
    def walk(parser, prefix=()):
        subparsers = [
            action
            for action in parser._actions
            if isinstance(action, argparse._SubParsersAction)
        ]
        if not subparsers:
            return [prefix]
        rows = []
        for action in subparsers:
            for name, child in action.choices.items():
                rows.extend(walk(child, prefix + (name,)))
        return rows

    return walk(_parser())


def parse_documented_cli(command):
    parts = shlex.split(command)
    if parts[:1] == ["hapa-language"]:
        arguments = parts[1:]
    elif parts[:3] == ["python3", "-m", "hapa_language"]:
        arguments = parts[3:]
    else:
        raise AssertionError("unsupported manifest CLI command")
    return _parser().parse_args(arguments)


class HapaNodeManifestTests(unittest.TestCase):
    def test_release_manifest_builder_is_current(self):
        result = subprocess.run(
            [
                sys.executable,
                "scripts/build_release_manifest.py",
                "--check",
            ],
            cwd=ROOT,
            text=True,
            capture_output=True,
            check=False,
        )
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_release_manifest_sidecar_and_local_artifact_digests_are_current(self):
        release_path = ROOT / "release" / "manifest.json"
        release_bytes = release_path.read_bytes()
        sidecar = (ROOT / "release" / "manifest.sha256").read_text(
            encoding="ascii"
        ).split()
        self.assertEqual(sidecar, [hashlib.sha256(release_bytes).hexdigest(), "manifest.json"])
        release = json.loads(release_bytes)
        application_rows = {
            row["path"]: row
            for row in release["artifacts"]
            if row["repository"] == "application"
        }
        for relative in ("hapa-node.json", "docs/documentation-manifest.json"):
            self.assertEqual(
                application_rows[relative]["sha256"],
                hashlib.sha256((ROOT / relative).read_bytes()).hexdigest(),
            )

    def test_manifest_is_closed_and_bound_to_live_identity(self):
        value = load_manifest()
        self.assertEqual(set(value), TOP_LEVEL_FIELDS)
        self.assertEqual(value["schema_version"], "hapa.node-manifest.v1")
        self.assertEqual(value["node_type"], NODE_ID)
        self.assertEqual(value["node_id"], NODE_ID)
        self.assertEqual(value["origin_namespace"], ORIGIN_NAMESPACE)
        self.assertEqual(value["version"], __version__)
        self.assertEqual(value["status"], "prototype_0_1_verified")
        self.assertEqual(value["repository"], ".")
        self.assertEqual(value["default_port"], DEFAULT_PORT)
        self.assertEqual(
            value["default_url"], "http://127.0.0.1:%d" % DEFAULT_PORT
        )
        self.assertNotIn(
            value["status"],
            {"planned", "scaffold", "implementation_in_progress", "complete", "production"},
        )

        self.assertEqual(
            set(value["launch_config"]),
            {
                "command",
                "source_command",
                "cwd",
                "host_env",
                "port_env",
                "state_env",
                "status_command",
                "stop_command",
            },
        )
        self.assertEqual(
            set(value["runtime"]),
            {
                "python",
                "node_sidecar",
                "sidecar_delivery",
                "peer_dependency_install",
                "state_env",
                "state_default",
            },
        )
        self.assertEqual(
            set(value["endpoints"]),
            {
                "ui",
                "health",
                "capabilities",
                "routes",
                "status",
                "readiness",
                "api",
                "docs",
                "docs_manifest",
            },
        )
        self.assertEqual(
            set(value["cli"]),
            {"command", "source_command", "format", "health", "capabilities", "smoke"},
        )
        self.assertEqual(set(value["surfaces"]), {"ui", "api", "cli", "docs"})
        self.assertEqual(
            set(value["parity"]),
            {
                "status",
                "api_cli",
                "api_cli_route_count",
                "cli_leaf_command_count",
                "browser",
                "matrix",
                "exceptions",
            },
        )
        self.assertEqual(
            set(value["connectivity"]),
            {
                "document",
                "status",
                "runtime_owner",
                "registry_status",
                "overwind_status",
                "anvil_status",
            },
        )
        self.assertEqual(
            set(value["publication_boundary"]),
            {
                "document",
                "origin_owner",
                "private_learner_source_of_record",
                "local_public_intent",
                "acknowledged_origin_source_of_record",
                "queue_status",
                "push_status",
                "overwind_integration_status",
                "overwind_subscriber_truth",
                "anvil_role",
            },
        )
        self.assertEqual(set(value["truth"]), {"product", "content", "pedagogical_effect", "network_scale"})
        self.assertEqual(
            value["truth"]["product"],
            "prototype_0_1_verified_data_foundation_milestone_staged_bounded_unreleased",
        )
        self.assertEqual(
            set(value["docs"]),
            {
                "readme",
                "agents",
                "api",
                "cli",
                "feature_parity",
                "connectivity",
                "publication_boundary",
                "card_plane",
                "data_foundation",
                "packaging",
                "limitations",
                "documentation_manifest",
            },
        )
        self.assertEqual(
            set(value["verification"]),
            {"route_inventory", "api_cli_test", "manifest_test", "packaging_test", "commands"},
        )

    def test_manifest_capabilities_routes_commands_and_docs_match_source(self):
        value = load_manifest()
        with tempfile.TemporaryDirectory() as state:
            service = HapaLanguageService(state_root=state, sync_runtime=None)
            capability_keys = set(service.capabilities()["capabilities"])
        self.assertEqual(set(value["capabilities"]), capability_keys)
        self.assertEqual(len(value["capabilities"]), len(set(value["capabilities"])))

        route_pairs = {(method, path) for method, path, _auth, _mutation, _status in ROUTE_INVENTORY}
        self.assertEqual(value["parity"]["api_cli_route_count"], len(route_pairs))
        self.assertEqual(value["parity"]["api_cli_route_count"], 105)
        for key, route in {
            "health": ("GET", "/health"),
            "capabilities": ("GET", "/capabilities"),
            "routes": ("GET", "/v1/routes"),
            "status": ("GET", "/v1/status"),
            "readiness": ("GET", "/v1/readiness"),
        }.items():
            self.assertEqual(value["endpoints"][key], route[1])
            self.assertIn(route, route_pairs)

        leaves = cli_leaf_commands()
        self.assertEqual(value["parity"]["cli_leaf_command_count"], len(leaves))
        self.assertEqual(len(leaves), 120)
        for field in ("health", "capabilities", "smoke"):
            parsed = parse_documented_cli(value["cli"][field])
            self.assertEqual(parsed.command, field)
        for field in ("command", "source_command"):
            self.assertEqual(parse_documented_cli(value["launch_config"][field]).command, "launch")
        self.assertEqual(parse_documented_cli(value["launch_config"]["status_command"]).server_action, "status")
        self.assertEqual(parse_documented_cli(value["launch_config"]["stop_command"]).server_action, "stop")

        for path in value["docs"].values():
            self.assertTrue((ROOT / path).is_file(), path)
        package_assets = set((ROOT / "package-assets.txt").read_text(encoding="utf-8").splitlines())
        self.assertIn("hapa-node.json", package_assets)
        for path in (
            value["docs"]["feature_parity"],
            value["docs"]["connectivity"],
            value["docs"]["publication_boundary"],
        ):
            self.assertIn(path, package_assets)

    def test_declared_exceptions_and_custody_are_truthful_and_closed(self):
        value = load_manifest()
        self.assertEqual(value["parity"]["status"], "verified_with_declared_surface_exceptions")
        self.assertEqual(
            value["parity"]["browser"],
            "verified_bounded_static_model_live_reaudit_blocked",
        )
        exceptions = value["parity"]["exceptions"]
        self.assertEqual({row["id"] for row in exceptions}, EXCEPTION_IDS)
        self.assertEqual(len(exceptions), len(EXCEPTION_IDS))
        for row in exceptions:
            self.assertEqual(set(row), {"id", "feature", "surfaces", "reason"})
            self.assertEqual(set(row["surfaces"]), {"ui", "api", "cli"})
            self.assertTrue(set(row["surfaces"].values()).issubset(SURFACE_STATES))
            self.assertTrue(row["feature"].strip())
            self.assertTrue(row["reason"].strip())

        self.assertEqual(
            value["connectivity"]["overwind_status"],
            "offline_event_export_and_strict_operator_attested_receipt_import_no_live_delivery",
        )
        self.assertEqual(
            value["connectivity"]["anvil_status"],
            "offline_validation_only_no_forge_no_apply",
        )
        boundary = value["publication_boundary"]
        self.assertEqual(boundary["queue_status"], "available")
        self.assertEqual(boundary["push_status"], "runtime_evidenced_dynamic")
        self.assertEqual(
            boundary["overwind_integration_status"],
            "offline_event_export_and_strict_operator_attested_postgres_receipt_import",
        )
        self.assertEqual(
            boundary["local_public_intent"],
            "sqlite_signed_outbox_local_unacknowledged",
        )
        self.assertEqual(
            value["runtime"]["sidecar_delivery"],
            "sources_and_pinned_lock_packaged",
        )
        self.assertEqual(
            value["runtime"]["peer_dependency_install"],
            "required_outside_wheel",
        )


if __name__ == "__main__":
    unittest.main()
