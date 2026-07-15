import hashlib
import http.client
import json
import re
import shlex
import tempfile
import threading
import unittest
from pathlib import Path
from urllib.parse import unquote

from hapa_language.api import create_server
from hapa_language.cli import _parser
from hapa_language.documentation import ENTRY_FIELDS, load_documentation_manifest


ROOT = Path(__file__).resolve().parents[1]
LINK = re.compile(r"(?<!!)\[[^]]+\]\(([^)]+)\)")
FENCE = re.compile(r"```(?:sh|bash)\n(.*?)```", re.DOTALL)


def request(server, path, method="GET"):
    connection = http.client.HTTPConnection("127.0.0.1", server.bind_port, timeout=5)
    connection.request(method, path, headers={"Host": f"127.0.0.1:{server.bind_port}"})
    response = connection.getresponse()
    body = response.read()
    headers = dict(response.getheaders())
    connection.close()
    return response.status, headers, body


class DocumentationManifestTests(unittest.TestCase):
    def test_closed_manifest_covers_every_shipped_document_resource_and_schema(self):
        manifest = load_documentation_manifest()
        entries = manifest["entries"]
        self.assertTrue(entries)
        self.assertTrue(all(set(entry) == ENTRY_FIELDS for entry in entries))
        expected = {
            path.relative_to(ROOT).as_posix()
            for path in (ROOT / "docs").rglob("*")
            if path.is_file() and path.name != "documentation-manifest.json" and path.suffix in {".md", ".json", ".png"}
        }
        expected.update(
            path.relative_to(ROOT).as_posix()
            for path in (ROOT / "schemas").iterdir()
            if path.is_file() and path.suffix in {".json", ".jsonld"}
        )
        self.assertIn("schemas/context.jsonld", expected)
        self.assertEqual({entry["source_path"] for entry in entries}, expected)
        package_assets = set((ROOT / "package-assets.txt").read_text(encoding="utf-8").splitlines())
        self.assertTrue(expected.issubset(package_assets))
        self.assertIn("docs/documentation-manifest.json", package_assets)

    def test_every_relative_markdown_link_exists_and_is_allowlisted(self):
        entries = load_documentation_manifest()["entries"]
        allowlisted = {entry["source_path"] for entry in entries}
        for source in sorted(ROOT / item for item in allowlisted if item.endswith(".md")):
            for raw in LINK.findall(source.read_text(encoding="utf-8")):
                target = unquote(raw.split("#", 1)[0].strip().strip("<>"))
                if not target or target.startswith(("http://", "https://", "mailto:")):
                    continue
                resolved = (source.parent / target).resolve()
                self.assertTrue(resolved.is_file(), f"{source.relative_to(ROOT)} -> {target}")
                self.assertIn(resolved.relative_to(ROOT).as_posix(), allowlisted, f"unserved link in {source.relative_to(ROOT)}")

    def test_documented_hapa_commands_are_accepted_by_the_cli_parser(self):
        commands = []
        for source in [ROOT / "README.md", *sorted((ROOT / "docs").rglob("*.md"))]:
            for block in FENCE.findall(source.read_text(encoding="utf-8")):
                logical = ""
                for raw in block.splitlines():
                    line = raw.strip()
                    if not line or line.startswith("#"):
                        continue
                    logical = (logical + " " + line.rstrip("\\").strip()).strip()
                    if line.endswith("\\"):
                        continue
                    if logical.startswith(("hapa-language ", "python3 -m hapa_language ")):
                        command = logical.replace("python3 -m hapa_language", "hapa-language", 1)
                        command = command.replace("<replica_current_version>", "1")
                        commands.append((source, command))
                    logical = ""
        self.assertGreaterEqual(len(commands), 70)
        for source, command in commands:
            argv = shlex.split(command)[1:]
            try:
                _parser().parse_args(argv)
            except (SystemExit, ValueError) as exc:
                self.fail(f"documented command does not parse in {source.relative_to(ROOT)}: {command}: {exc}")


class DocumentationHttpTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.server = create_server(port=0, state_root=Path(self.temp.name) / "state")
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=3)
        self.temp.cleanup()

    def test_manifest_and_every_allowlisted_asset_traverse_with_exact_digest(self):
        status, headers, body = request(self.server, "/docs/manifest.json")
        self.assertEqual(status, 200)
        self.assertIn("application/json", headers["Content-Type"])
        manifest = json.loads(body)
        for entry in manifest["entries"]:
            with self.subTest(path=entry["request_path"]):
                status, headers, body = request(self.server, entry["request_path"])
                self.assertEqual(status, 200)
                self.assertEqual(hashlib.sha256(body).hexdigest(), entry["sha256"])
                self.assertEqual(headers["Content-Type"], entry["media_type"])
        status, _headers, body = request(self.server, "/docs", "HEAD")
        self.assertEqual((status, body), (200, b""))

    def test_unlisted_and_traversal_paths_fail_closed(self):
        for path in ("/docs/not-listed.md", "/docs/../README.md", "/docs/%2e%2e/README.md", "/schemas/not-listed.json"):
            with self.subTest(path=path):
                self.assertEqual(request(self.server, path)[0], 404)


if __name__ == "__main__":
    unittest.main()
