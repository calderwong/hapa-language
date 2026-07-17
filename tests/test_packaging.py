import hashlib
import json
import os
import subprocess
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


class CleanWheelTests(unittest.TestCase):
    def test_macos_launcher_is_executable_and_contains_no_authority(self):
        launcher = ROOT / "bin" / "Hapa Language.command"
        self.assertTrue(launcher.stat().st_mode & 0o111)
        source = launcher.read_text(encoding="utf-8")
        self.assertIn("hapa-language launch --open", source)
        self.assertIn("python3 -m hapa_language launch --open", source)
        for prohibited in ("bootstrap=", "Bearer ", "access_token", "api-token"):
            self.assertNotIn(prohibited, source)

    def test_wheel_metadata_entrypoint_assets_and_isolated_runtime(self):
        with tempfile.TemporaryDirectory() as temporary:
            work = Path(temporary)
            wheelhouse = work / "wheelhouse"
            wheelhouse.mkdir()
            frontend = subprocess.run(
                [
                    sys.executable,
                    "-c",
                    "import json,setuptools,wheel; print(json.dumps([setuptools.__version__,wheel.__version__]))",
                ],
                cwd=str(ROOT),
                text=True,
                capture_output=True,
                check=False,
            )
            self.assertEqual(frontend.returncode, 0, frontend.stdout + frontend.stderr)
            self.assertEqual(json.loads(frontend.stdout), ["58.0.4", "0.37.0"])
            build = subprocess.run(
                [
                    sys.executable,
                    "-m",
                    "pip",
                    "wheel",
                    ".",
                    "--no-build-isolation",
                    "--no-deps",
                    "--wheel-dir",
                    str(wheelhouse),
                ],
                cwd=str(ROOT),
                text=True,
                capture_output=True,
                check=False,
            )
            self.assertEqual(build.returncode, 0, build.stdout + build.stderr)
            wheels = list(wheelhouse.glob("hapa_language-0.1.0-*.whl"))
            self.assertEqual(len(wheels), 1)
            wheel = wheels[0]
            with zipfile.ZipFile(str(wheel)) as archive:
                names = set(archive.namelist())
                metadata_name = next(
                    name for name in names if name.endswith(".dist-info/METADATA")
                )
                metadata = archive.read(metadata_name).decode("utf-8")
                entry_points = archive.read(
                    next(name for name in names if name.endswith(".dist-info/entry_points.txt"))
                ).decode("utf-8")
                release_bytes = archive.read(
                    "hapa_language/_assets/release/manifest.json"
                )
                release_digest = archive.read(
                    "hapa_language/_assets/release/manifest.sha256"
                ).decode("ascii").split()[0]
                boundary_custody_bytes = archive.read(
                    "hapa_language/_assets/release/wiktextract-boundary-manifest.json"
                )
                boundary_custody_digest = archive.read(
                    "hapa_language/_assets/release/wiktextract-boundary-manifest.sha256"
                ).decode("ascii").split()[0]
                wiktextract_launcher = archive.read(
                    "hapa_language/wiktextract_launcher.py"
                )
                wiktextract_boundary = archive.read(
                    "hapa_language/wiktextract_fixture_boundary.py"
                )
                wiktextract_supervisor = archive.read(
                    "hapa_language/wiktextract_supervisor.py"
                )
            self.assertIn("Name: hapa-language", metadata)
            self.assertIn("Version: 0.1.0", metadata)
            self.assertIn("hapa-language = hapa_language.cli:main", entry_points)
            self.assertEqual(hashlib.sha256(release_bytes).hexdigest(), release_digest)
            release_manifest = json.loads(release_bytes)
            self.assertEqual(
                release_manifest["schema_version"],
                "hapa.language.release-manifest.v1",
            )
            self.assertEqual(
                release_manifest["verification"]["final_full_suite"]["status"],
                "passed",
            )
            self.assertEqual(
                release_manifest["authority_scope"],
                "dated_prototype_evidence_index_not_current_executable_custody",
            )
            self.assertEqual(
                release_manifest["artifact_path_semantics"],
                "dated_evidence_labels_only_not_current_worktree_assertions",
            )
            self.assertEqual(
                release_manifest["current_executable_custody"],
                "release/wiktextract-boundary-manifest.json",
            )
            self.assertFalse(
                any(
                    row.get("evidence_class") == "trusted_wiktextract_launcher"
                    for row in release_manifest["artifacts"]
                )
            )
            self.assertEqual(
                hashlib.sha256(boundary_custody_bytes).hexdigest(),
                boundary_custody_digest,
            )
            boundary_custody = json.loads(boundary_custody_bytes)
            self.assertEqual(
                set(boundary_custody),
                {
                    "schema_version",
                    "authority_scope",
                    "historical_release_packet",
                    "artifacts",
                },
            )
            self.assertEqual(
                boundary_custody["schema_version"],
                "hapa.language.wiktextract-boundary-custody.v1",
            )
            self.assertEqual(
                boundary_custody["authority_scope"],
                "current_application_package_wiktextract_executable_boundary",
            )
            self.assertEqual(
                boundary_custody["historical_release_packet"],
                "manifest.json_is_dated_evidence_only_not_executable_custody",
            )
            launcher_rows = boundary_custody["artifacts"]
            packaged_boundaries = {
                "hapa_language/wiktextract_launcher.py": wiktextract_launcher,
                "hapa_language/wiktextract_fixture_boundary.py": wiktextract_boundary,
                "hapa_language/wiktextract_supervisor.py": wiktextract_supervisor,
            }
            self.assertEqual(
                {row["path"] for row in launcher_rows}, set(packaged_boundaries)
            )
            for row in launcher_rows:
                self.assertEqual(
                    set(row), {"path", "sha256", "authority"}
                )
                self.assertEqual(row["authority"], "current_executable_boundary")
                self.assertEqual(
                    row["sha256"],
                    hashlib.sha256(packaged_boundaries[row["path"]]).hexdigest(),
                )
            manifest_rows = (ROOT / "package-assets.txt").read_text(
                encoding="utf-8"
            ).splitlines()
            expected_assets = {
                "hapa_language/_assets/" + row for row in manifest_rows
            }
            actual_assets = {
                name
                for name in names
                if name.startswith("hapa_language/_assets/")
                and not name.endswith("/")
            }
            self.assertEqual(actual_assets, expected_assets)
            required = {
                "hapa_language/_assets/data/index.json",
                "hapa_language/_assets/web/index.html",
                "hapa_language/_assets/schemas/card-manifest.schema.json",
                "hapa_language/_assets/schemas/hapa-card-envelope.schema.json",
                "hapa_language/_assets/schemas/hapa-card-event.schema.json",
                "hapa_language/_assets/schemas/card-plane-receipt.schema.json",
                "hapa_language/_assets/docs/PRODUCT_REQUIREMENTS.md",
                "hapa_language/_assets/docs/FEATURE_PARITY.md",
                "hapa_language/_assets/docs/HAPA_CONNECTIVITY.md",
                "hapa_language/_assets/docs/PUBLICATION_BOUNDARY.md",
                "hapa_language/_assets/docs/CARD_PLANE.md",
                "hapa_language/_assets/docs/RELEASE_EVIDENCE.md",
                "hapa_language/_assets/release/manifest.json",
                "hapa_language/_assets/release/manifest.sha256",
                "hapa_language/_assets/release/wiktextract-boundary-manifest.json",
                "hapa_language/_assets/release/wiktextract-boundary-manifest.sha256",
                "hapa_language/_assets/hapa-node.json",
                "hapa_language/_assets/sidecar/package-lock.json",
                "hapa_language/_assets/sidecar/identity.mjs",
                "hapa_language/_assets/bin/Hapa Language.command",
            }
            self.assertTrue(required.issubset(names), sorted(required - names))
            self.assertFalse(any("node_modules" in name for name in names))
            self.assertFalse(
                any(
                    marker in name
                    for name in names
                    for marker in (".env", ".DS_Store", "__pycache__")
                )
            )

            target = work / "installed"
            install = subprocess.run(
                [
                    sys.executable,
                    "-m",
                    "pip",
                    "install",
                    "--no-deps",
                    "--target",
                    str(target),
                    str(wheel),
                ],
                cwd=str(work),
                text=True,
                capture_output=True,
                check=False,
            )
            self.assertEqual(install.returncode, 0, install.stdout + install.stderr)
            entrypoint = target / "bin" / "hapa-language"
            self.assertTrue(entrypoint.is_file())
            packaged_launcher = (
                target
                / "hapa_language"
                / "_assets"
                / "bin"
                / "Hapa Language.command"
            )
            self.assertTrue(packaged_launcher.stat().st_mode & 0o111)
            packaged_launcher_source = packaged_launcher.read_text(encoding="utf-8")
            self.assertIn("hapa-language launch --open", packaged_launcher_source)
            for prohibited in ("bootstrap=", "Bearer ", "access_token", "api-token"):
                self.assertNotIn(prohibited, packaged_launcher_source)

            environment = dict(os.environ)
            environment["PYTHONPATH"] = str(target)
            environment.pop("NODE_PATH", None)
            state_root = work / "state"
            about = subprocess.run(
                [str(entrypoint), "--state-root", str(state_root), "about"],
                cwd=str(work),
                env=environment,
                text=True,
                capture_output=True,
                check=False,
            )
            self.assertEqual(about.returncode, 0, about.stdout + about.stderr)
            result = json.loads(about.stdout)
            self.assertEqual(result["version"], "0.1.0")

            manifest = json.loads(
                (target / "hapa_language" / "_assets" / "hapa-node.json").read_text(
                    encoding="utf-8"
                )
            )
            self.assertEqual(manifest["status"], "prototype_0_1_verified")
            self.assertEqual(
                manifest["runtime"]["sidecar_delivery"],
                "sources_and_pinned_lock_packaged",
            )

            disclosed = subprocess.run(
                [str(entrypoint), "--state-root", str(state_root), "capabilities"],
                cwd=str(work),
                env=environment,
                text=True,
                capture_output=True,
                check=False,
            )
            self.assertEqual(
                disclosed.returncode,
                0,
                disclosed.stdout + disclosed.stderr,
            )
            installed_capabilities = json.loads(disclosed.stdout)["capabilities"]
            peer_sync = installed_capabilities["peer_sync"]
            self.assertEqual(
                peer_sync["packaging_boundary"],
                "sidecar_sources_and_lock_packaged_dependencies_external",
            )
            self.assertEqual(
                peer_sync["dependency_install"],
                "required_for_peer_sync",
            )
            self.assertFalse(peer_sync["available"])
            publication = installed_capabilities["publication"]
            self.assertTrue(publication["queue"]["available"])
            self.assertFalse(publication["push"]["available"])

            smoke = subprocess.run(
                [str(entrypoint), "--state-root", str(work / "smoke-state"), "smoke"],
                cwd=str(work),
                env=environment,
                text=True,
                capture_output=True,
                check=False,
            )
            self.assertEqual(smoke.returncode, 0, smoke.stdout + smoke.stderr)
            smoke_result = json.loads(smoke.stdout)
            self.assertTrue(smoke_result["ok"])
            self.assertTrue(smoke_result["isolated_state"])

            probe = subprocess.run(
                [
                    sys.executable,
                    "-c",
                    (
                        "import hashlib,json,threading,urllib.request; "
                        "from hapa_language.api import create_server; "
                        "from hapa_language.constants import asset_root; "
                        "assert asset_root('data').name == 'data'; "
                        "s=create_server(port=0,state_root=r'%s'); "
                        "t=threading.Thread(target=s.serve_forever,daemon=True);t.start(); "
                        "base='http://127.0.0.1:%%d'%%s.bind_port; "
                        "manifest=json.loads(urllib.request.urlopen(base+'/docs/manifest.json',timeout=5).read()); "
                        "bodies=[urllib.request.urlopen(base+e['request_path'],timeout=5).read() for e in manifest['entries']]; "
                        "assertion=lambda value: value or (_ for _ in ()).throw(AssertionError()); "
                        "assertion(all(hashlib.sha256(body).hexdigest()==entry['sha256'] for body,entry in zip(bodies,manifest['entries']))); "
                        "head=urllib.request.urlopen(urllib.request.Request(base+'/docs/README.md',method='HEAD'),timeout=5); "
                        "assertion(head.status==200 and head.read()==b''); "
                        "s.shutdown(); s.server_close()"
                    )
                    % state_root,
                ],
                cwd=str(work),
                env=environment,
                text=True,
                capture_output=True,
                check=False,
            )
            self.assertEqual(probe.returncode, 0, probe.stdout + probe.stderr)

            durable_state = work / "durable-state"
            seed = subprocess.run(
                [
                    str(entrypoint),
                    "--state-root",
                    str(durable_state),
                    "profile",
                    "onboard",
                    "--learner-id",
                    "learner:package",
                    "--known-language",
                    "ja",
                    "--goal",
                    "notice_meaning_differences",
                    "--privacy-acknowledged",
                    "--idempotency-key",
                    "package.slot.seed",
                ],
                cwd=str(work),
                env=environment,
                text=True,
                capture_output=True,
                check=False,
            )
            self.assertEqual(seed.returncode, 0, seed.stdout + seed.stderr)
            seeded_result = json.loads(seed.stdout)
            seeded = {
                "digest": seeded_result["receipt"]["digest"],
                "profile": seeded_result["profile"],
            }

            launched = subprocess.run(
                [
                    str(entrypoint),
                    "--state-root",
                    str(durable_state),
                    "launch",
                    "--port",
                    "0",
                ],
                cwd=str(work),
                env=environment,
                text=True,
                capture_output=True,
                check=False,
            )
            self.assertEqual(launched.returncode, 0, launched.stdout + launched.stderr)
            self.assertEqual(json.loads(launched.stdout)["status"], "running")
            stopped = subprocess.run(
                [str(entrypoint), "--state-root", str(durable_state), "server", "stop"],
                cwd=str(work),
                env=environment,
                text=True,
                capture_output=True,
                check=False,
            )
            self.assertEqual(stopped.returncode, 0, stopped.stdout + stopped.stderr)

            second_target = work / "installed-next"
            second_install = subprocess.run(
                [
                    sys.executable,
                    "-m",
                    "pip",
                    "install",
                    "--no-deps",
                    "--target",
                    str(second_target),
                    str(wheel),
                ],
                cwd=str(work),
                text=True,
                capture_output=True,
                check=False,
            )
            self.assertEqual(
                second_install.returncode,
                0,
                second_install.stdout + second_install.stderr,
            )

            def read_slot(selected_target):
                selected_environment = dict(os.environ)
                selected_environment["PYTHONPATH"] = str(selected_target)
                read = subprocess.run(
                    [
                        sys.executable,
                        "-c",
                        (
                            "import json; from hapa_language.service import HapaLanguageService; "
                            "s=HapaLanguageService(state_root=r'%s',sync_runtime=None); "
                            "e=s.storage.events('private'); "
                            "print(json.dumps({'digest':e[0]['digest'],'profile':s.profile('learner:package')['profile']},sort_keys=True))"
                        )
                        % durable_state,
                    ],
                    cwd=str(work),
                    env=selected_environment,
                    text=True,
                    capture_output=True,
                    check=False,
                )
                self.assertEqual(read.returncode, 0, read.stdout + read.stderr)
                return json.loads(read.stdout)

            upgraded = read_slot(second_target)
            rolled_back = read_slot(target)
            self.assertEqual(upgraded, seeded)
            self.assertEqual(rolled_back, seeded)


if __name__ == "__main__":
    unittest.main()
