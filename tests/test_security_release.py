import base64
import contextlib
import http.client
import io
import json
import os
import stat
import subprocess
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

from hapa_language.api import MAX_REQUEST_BODY, create_server
from hapa_language.auth import (
    SENSITIVE_QUERY_NAMES,
    AuthorizationError,
    load_or_create_bearer_token,
)
from hapa_language.constants import STATE_ENV, state_root as configured_state_root
from hapa_language.service import HapaLanguageService
from hapa_language.storage import Storage, StorageError


CANARY = "HAPA_PRIVATE_CANARY_SECURITY_RELEASE"
ROOT = Path(__file__).resolve().parents[1]


def _tree_snapshot(root):
    root = Path(root)
    rows = []
    if root.exists() or root.is_symlink():
        details = root.lstat()
        rows.append((".", stat.S_IMODE(details.st_mode), details.st_size, None))
    if root.is_dir() and not root.is_symlink():
        for path in sorted(root.rglob("*"), key=lambda item: str(item.relative_to(root))):
            details = path.lstat()
            relative = str(path.relative_to(root))
            if path.is_symlink():
                value = os.readlink(path)
            elif path.is_file():
                value = path.read_bytes()
            else:
                value = None
            rows.append((relative, stat.S_IMODE(details.st_mode), details.st_size, value))
    return rows


def _encoded_secret():
    return base64.urlsafe_b64encode(os.urandom(32)).rstrip(b"=") + b"\n"


class SecretContainmentReleaseTests(unittest.TestCase):
    def assert_unsafe_secret_path(self, operation):
        with self.assertRaises(AuthorizationError) as caught:
            operation()
        self.assertEqual(caught.exception.code, "unsafe_secret_path")
        self.assertEqual(caught.exception.status, 500)
        self.assertEqual(caught.exception.message, "secret storage path is unsafe")

    def test_owner_only_secret_creation_and_replay(self):
        with tempfile.TemporaryDirectory() as temporary:
            state = Path(temporary) / "new-state"
            first = load_or_create_bearer_token(state)
            second = load_or_create_bearer_token(state)
            self.assertEqual(first, second)
            self.assertEqual(len(first), 43)
            self.assertEqual(stat.S_IMODE(state.stat().st_mode), 0o700)
            self.assertEqual(
                stat.S_IMODE((state / "secrets").stat().st_mode), 0o700
            )
            self.assertEqual(
                stat.S_IMODE((state / "secrets" / "api-token").stat().st_mode),
                0o600,
            )

    def test_symlinked_state_root_is_rejected_without_touching_target(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            outside = root / "outside-state"
            outside.mkdir(mode=0o755)
            (outside / "owner-data").write_bytes(b"do-not-touch")
            alias = root / "state-alias"
            alias.symlink_to(outside, target_is_directory=True)
            before = _tree_snapshot(outside)

            self.assert_unsafe_secret_path(
                lambda: load_or_create_bearer_token(alias)
            )

            self.assertEqual(_tree_snapshot(outside), before)
            self.assertFalse((outside / "secrets").exists())

    def test_symlinked_secret_directory_is_rejected_before_chmod_or_create(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            state = root / "state"
            state.mkdir(mode=0o700)
            outside = root / "outside-secrets"
            outside.mkdir(mode=0o755)
            (outside / "owner-data").write_bytes(b"do-not-touch")
            (state / "secrets").symlink_to(outside, target_is_directory=True)
            before = _tree_snapshot(outside)

            self.assert_unsafe_secret_path(
                lambda: load_or_create_bearer_token(state)
            )

            self.assertEqual(_tree_snapshot(outside), before)
            self.assertFalse((outside / "api-token").exists())

    def test_symlinked_token_is_rejected_without_reading_or_chmodding_target(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            state = root / "state"
            secrets = state / "secrets"
            secrets.mkdir(parents=True, mode=0o700)
            outside = root / "outside-token"
            outside.mkdir(mode=0o755)
            target = outside / "owner-token"
            target.write_bytes(_encoded_secret())
            os.chmod(target, 0o600)
            (secrets / "api-token").symlink_to(target)
            before = _tree_snapshot(outside)

            self.assert_unsafe_secret_path(
                lambda: load_or_create_bearer_token(state)
            )

            self.assertEqual(_tree_snapshot(outside), before)

    def test_parent_swap_uses_directory_descriptors_and_never_writes_outside(self):
        if not os.supports_dir_fd or os.open not in os.supports_dir_fd:
            self.skipTest("directory-relative open is unavailable")
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            state = root / "state"
            secrets = state / "secrets"
            secrets.mkdir(parents=True, mode=0o700)
            outside = root / "outside"
            outside.mkdir(mode=0o755)
            (outside / "owner-data").write_bytes(b"do-not-touch")
            before = _tree_snapshot(outside)
            real_open = os.open
            swapped = [False]

            def racing_open(path, flags, mode=0o777, *, dir_fd=None):
                if (
                    path == "api-token"
                    and dir_fd is not None
                    and flags & os.O_CREAT
                    and not swapped[0]
                ):
                    swapped[0] = True
                    secrets.rename(state / "secrets-original")
                    secrets.symlink_to(outside, target_is_directory=True)
                return real_open(path, flags, mode, dir_fd=dir_fd)

            with mock.patch("hapa_language.auth.os.open", side_effect=racing_open):
                self.assert_unsafe_secret_path(
                    lambda: load_or_create_bearer_token(state)
                )

            self.assertTrue(swapped[0])
            self.assertEqual(_tree_snapshot(outside), before)
            self.assertFalse((outside / "api-token").exists())


class StorageContainmentReleaseTests(unittest.TestCase):
    def assert_unsafe_storage_path(self, expected, operation):
        with self.assertRaises(StorageError) as caught:
            operation()
        self.assertEqual(str(caught.exception), expected)
        self.assertNotIn("/", str(caught.exception))

    def test_real_selected_root_creates_owner_only_storage(self):
        with tempfile.TemporaryDirectory() as temporary:
            state = Path(temporary) / "selected-state"
            store = Storage(state)
            self.assertEqual(store.state_root, state.resolve())
            self.assertEqual(stat.S_IMODE(state.stat().st_mode), 0o700)
            self.assertEqual(
                stat.S_IMODE((state / "database").stat().st_mode), 0o700
            )
            for partition in ("private", "public"):
                path = store.path(partition)
                self.assertTrue(path.is_file())
                self.assertFalse(path.is_symlink())
                self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)

    def test_mac_logical_var_alias_is_pinned_physically_and_backup_counted_once(self):
        if not Path("/var").is_symlink():
            self.skipTest("macOS /var physical-path alias is unavailable")
        with tempfile.TemporaryDirectory() as temporary:
            logical = Path(temporary) / "selected-state"
            self.assertTrue(str(logical).startswith("/var/"))
            service = HapaLanguageService(state_root=logical)
            self.assertEqual(service.state_root, logical.resolve())
            created = service.backup_create(
                {"acknowledge_private_plaintext": True},
                "security-release-mac-alias",
            )
            self.assertTrue(Path(created["path"]).is_dir())
            status = service.backup_status()
            self.assertEqual(status["backup_count"], 1)
            self.assertEqual(status["managed_backup_count"], 1)
            self.assertEqual(status["receipt_backup_count"], 1)

    def test_symlinked_state_root_is_rejected_without_target_mutation(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            outside = root / "outside"
            outside.mkdir(mode=0o755)
            (outside / "owner-data").write_bytes(b"do-not-touch")
            alias = root / "selected-state"
            alias.symlink_to(outside, target_is_directory=True)
            before = _tree_snapshot(outside)

            self.assert_unsafe_storage_path(
                "state root is unsafe", lambda: Storage(alias)
            )

            self.assertEqual(_tree_snapshot(outside), before)
            self.assertFalse((outside / "database").exists())

    def test_symlinked_database_root_is_rejected_without_target_mutation(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            state = root / "state"
            state.mkdir(mode=0o700)
            outside = root / "outside"
            outside.mkdir(mode=0o755)
            (outside / "owner-data").write_bytes(b"do-not-touch")
            (state / "database").symlink_to(outside, target_is_directory=True)
            before = _tree_snapshot(outside)

            self.assert_unsafe_storage_path(
                "database root is unsafe", lambda: Storage(state)
            )

            self.assertEqual(_tree_snapshot(outside), before)
            self.assertFalse((outside / "private.sqlite3").exists())
            self.assertFalse((outside / "public.sqlite3").exists())

    def test_symlinked_database_file_is_rejected_without_sidecars_or_mutation(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            database = root / "state" / "database"
            database.mkdir(parents=True, mode=0o700)
            outside = root / "outside"
            outside.mkdir(mode=0o755)
            target = outside / "owner-database"
            target.write_bytes(b"do-not-touch")
            os.chmod(target, 0o644)
            (database / "private.sqlite3").symlink_to(target)
            before = _tree_snapshot(outside)

            self.assert_unsafe_storage_path(
                "database path is unsafe", lambda: Storage(root / "state")
            )

            self.assertEqual(_tree_snapshot(outside), before)
            self.assertFalse((database / "private.sqlite3-wal").exists())
            self.assertFalse((database / "private.sqlite3-shm").exists())

    def test_hardlinked_database_file_is_rejected_without_target_mutation(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            database = root / "state" / "database"
            database.mkdir(parents=True, mode=0o700)
            outside = root / "outside"
            outside.mkdir(mode=0o755)
            target = outside / "owner-database"
            target.write_bytes(b"do-not-touch")
            os.chmod(target, 0o640)
            os.link(target, database / "private.sqlite3")
            before = _tree_snapshot(outside)

            self.assert_unsafe_storage_path(
                "database path is unsafe", lambda: Storage(root / "state")
            )

            self.assertEqual(_tree_snapshot(outside), before)
            self.assertFalse((database / "private.sqlite3-wal").exists())
            self.assertFalse((database / "private.sqlite3-shm").exists())

    def test_symlinked_sidecar_is_rejected_before_connection(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            store = Storage(root / "state")
            outside = root / "outside"
            outside.mkdir(mode=0o755)
            target = outside / "owner-sidecar"
            target.write_bytes(b"do-not-touch")
            sidecar = Path(str(store.path("private")) + "-wal")
            if sidecar.exists() or sidecar.is_symlink():
                sidecar.unlink()
            sidecar.symlink_to(target)
            before = _tree_snapshot(outside)

            self.assert_unsafe_storage_path(
                "database path is unsafe", lambda: store.connect("private")
            )

            self.assertEqual(_tree_snapshot(outside), before)

    def test_hardlinked_sidecar_is_rejected_before_connection(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            store = Storage(root / "state")
            outside = root / "outside"
            outside.mkdir(mode=0o755)
            target = outside / "owner-sidecar"
            target.write_bytes(b"do-not-touch")
            sidecar = Path(str(store.path("private")) + "-shm")
            if sidecar.exists() or sidecar.is_symlink():
                sidecar.unlink()
            os.link(target, sidecar)
            before = _tree_snapshot(outside)

            self.assert_unsafe_storage_path(
                "database path is unsafe", lambda: store.connect("private")
            )

            self.assertEqual(_tree_snapshot(outside), before)

    def test_replaced_state_root_is_rejected_before_connection(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            state = root / "state"
            store = Storage(state)
            outside = root / "outside"
            outside.mkdir(mode=0o755)
            (outside / "owner-data").write_bytes(b"do-not-touch")
            state.rename(root / "original-state")
            state.symlink_to(outside, target_is_directory=True)
            before = _tree_snapshot(outside)

            self.assert_unsafe_storage_path(
                "state root is unsafe", lambda: store.connect("private")
            )

            self.assertEqual(_tree_snapshot(outside), before)

    def test_api_rejects_symlinked_explicit_root_before_service_setup(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            outside = root / "outside"
            outside.mkdir(mode=0o755)
            (outside / "owner-data").write_bytes(b"do-not-touch")
            alias = root / "selected-state"
            alias.symlink_to(outside, target_is_directory=True)
            before = _tree_snapshot(outside)

            self.assert_unsafe_storage_path(
                "state root is unsafe",
                lambda: create_server(port=0, state_root=alias),
            )

            self.assertEqual(_tree_snapshot(outside), before)
            self.assertFalse((outside / "database").exists())
            self.assertFalse((outside / "secrets").exists())

    def test_service_rejects_symlinked_explicit_root_before_storage_setup(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            outside = root / "outside"
            outside.mkdir(mode=0o755)
            (outside / "owner-data").write_bytes(b"do-not-touch")
            alias = root / "selected-state"
            alias.symlink_to(outside, target_is_directory=True)
            before = _tree_snapshot(outside)

            self.assert_unsafe_storage_path(
                "state root is unsafe",
                lambda: HapaLanguageService(state_root=alias),
            )

            self.assertEqual(_tree_snapshot(outside), before)
            self.assertFalse((outside / "database").exists())
            self.assertFalse((outside / "secrets").exists())

    def test_configured_root_preserves_final_component_for_storage_rejection(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            outside = root / "outside"
            outside.mkdir(mode=0o755)
            (outside / "owner-data").write_bytes(b"do-not-touch")
            alias = root / "configured-state"
            alias.symlink_to(outside, target_is_directory=True)
            before = _tree_snapshot(outside)

            with mock.patch.dict(os.environ, {STATE_ENV: str(alias)}):
                selected = configured_state_root()
                self.assertEqual(selected, alias.absolute())
                self.assertTrue(selected.is_symlink())
                self.assert_unsafe_storage_path(
                    "state root is unsafe", lambda: create_server(port=0)
                )

            self.assertEqual(_tree_snapshot(outside), before)
            self.assertFalse((outside / "database").exists())
            self.assertFalse((outside / "secrets").exists())


class HttpSecurityReleaseTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.server = create_server(port=0, state_root=self.temporary.name)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.host = "127.0.0.1:%d" % self.server.bind_port
        self.origin = "http://" + self.host
        self.bearer = "Bearer " + self.server.api_token

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=2)
        self.temporary.cleanup()

    def request(self, method, path, body=None, headers=None):
        connection = http.client.HTTPConnection(
            "127.0.0.1", self.server.bind_port, timeout=3
        )
        request_headers = {"Host": self.host}
        request_headers.update(headers or {})
        encoded = body
        if isinstance(body, dict):
            encoded = json.dumps(body).encode("utf-8")
            request_headers.setdefault("Content-Type", "application/json")
        connection.request(method, path, body=encoded, headers=request_headers)
        response = connection.getresponse()
        raw = response.read()
        result = response.status, dict(response.getheaders()), json.loads(raw)
        connection.close()
        return result

    def exchange(self):
        bootstrap = self.server.create_bootstrap()
        status, headers, payload = self.request(
            "POST",
            "/session/exchange",
            {"bootstrap": bootstrap},
            {"Origin": self.origin},
        )
        self.assertEqual(status, 200)
        return (
            headers["Set-Cookie"].split(";", 1)[0],
            payload["csrf_token"],
            bootstrap,
        )

    def histories(self):
        return {
            partition: {
                "events": self.server.service.storage.events(partition),
                "digest": self.server.service.storage.projection_digest(partition),
            }
            for partition in ("private", "public")
        }

    def assert_minimized(self, payload, *secrets):
        rendered = json.dumps(payload, sort_keys=True)
        for secret in secrets:
            self.assertNotIn(secret, rendered)
        self.assertNotIn(self.temporary.name, rendered)

    def test_every_advertised_v1_post_is_auth_origin_and_csrf_guarded(self):
        paths = sorted(
            row["path"]
            for row in self.server.service.routes()["routes"]
            if row["method"] == "POST" and row["path"].startswith("/v1/")
        )
        self.assertGreaterEqual(len(paths), 30)
        cookie, csrf, bootstrap = self.exchange()
        before = self.histories()
        for path in paths:
            with self.subTest(path=path, gate="authentication"):
                status, _headers, payload = self.request(
                    "POST", path, {}, {"Origin": self.origin}
                )
                self.assertEqual(status, 401)
                self.assertIn(
                    payload["error"]["code"], {"session_required", "bearer_required"}
                )
                self.assert_minimized(payload, bootstrap, csrf, self.server.api_token)
            with self.subTest(path=path, gate="origin"):
                status, _headers, payload = self.request(
                    "POST",
                    path,
                    {},
                    {
                        "Authorization": self.bearer,
                        "Origin": "http://evil.example",
                    },
                )
                self.assertEqual(status, 403)
                self.assertEqual(payload["error"]["code"], "invalid_origin")
                self.assert_minimized(payload, bootstrap, csrf, self.server.api_token)
            with self.subTest(path=path, gate="csrf"):
                status, _headers, payload = self.request(
                    "POST",
                    path,
                    {},
                    {"Cookie": cookie, "Origin": self.origin},
                )
                self.assertEqual(status, 403)
                self.assertEqual(payload["error"]["code"], "csrf_required")
                self.assert_minimized(payload, bootstrap, csrf, self.server.api_token)
        self.assertEqual(self.histories(), before)

    def test_every_advertised_stored_mutation_requires_safe_idempotency_key(self):
        paths = sorted(
            row["path"]
            for row in self.server.service.routes()["routes"]
            if row["method"] == "POST"
            and row["mutation"] is True
            and row["path"].startswith("/v1/")
        )
        self.assertEqual(len(paths), 26)
        before = self.histories()
        for path in paths:
            with self.subTest(path=path, gate="required"):
                status, _headers, payload = self.request(
                    "POST", path, {}, {"Authorization": self.bearer}
                )
                self.assertEqual(status, 400)
                self.assertEqual(
                    payload["error"]["code"], "idempotency_key_required"
                )
                self.assert_minimized(payload, self.server.api_token)
            with self.subTest(path=path, gate="syntax"):
                status, _headers, payload = self.request(
                    "POST",
                    path,
                    {},
                    {
                        "Authorization": self.bearer,
                        "Idempotency-Key": "unsafe key",
                    },
                )
                self.assertEqual(status, 400)
                self.assertEqual(
                    payload["error"]["code"], "invalid_idempotency_key"
                )
                self.assert_minimized(payload, self.server.api_token)
        self.assertEqual(self.histories(), before)

    def test_duplicate_json_media_body_and_method_smuggling_do_not_mutate(self):
        before = self.histories()
        raw = (
            '{"learner_id":"learner:local","nested":{"private":"%s",'
            '"private":"changed"}}' % CANARY
        ).encode("utf-8")
        status, _headers, payload = self.request(
            "POST",
            "/v1/profile/onboarding",
            raw,
            {
                "Authorization": self.bearer,
                "Content-Type": "application/json",
                "Idempotency-Key": "security-release-duplicate",
            },
        )
        self.assertEqual(status, 400)
        self.assertEqual(payload["error"]["code"], "invalid_json")
        self.assert_minimized(payload, CANARY, self.server.api_token)

        status, _headers, payload = self.request(
            "POST",
            "/v1/profile/onboarding",
            b"RIFF" + b"x" * 16,
            {"Authorization": self.bearer, "Content-Type": "audio/wav"},
        )
        self.assertEqual(status, 415)
        self.assertEqual(payload["error"]["code"], "json_content_type_required")

        status, _headers, payload = self.request(
            "POST",
            "/v1/profile/onboarding",
            headers={
                "Authorization": self.bearer,
                "Content-Type": "application/json",
                "Content-Length": str(MAX_REQUEST_BODY + 1),
            },
        )
        self.assertEqual(status, 413)
        self.assertEqual(payload["error"]["code"], "request_too_large")

        for method in ("PUT", "PATCH", "DELETE", "OPTIONS", "TRACE"):
            with self.subTest(method=method):
                status, _headers, payload = self.request(
                    method,
                    "/v1/profile/onboarding",
                    headers={"Authorization": self.bearer},
                )
                self.assertEqual(status, 405)
                self.assertEqual(payload["error"]["code"], "method_not_allowed")
        self.assertEqual(self.histories(), before)

    def test_sensitive_url_and_traversal_probes_are_minimized(self):
        for name in sorted(SENSITIVE_QUERY_NAMES):
            with self.subTest(query=name):
                secret = CANARY + "_" + name
                status, _headers, payload = self.request(
                    "GET", "/health?%s=%s" % (name.swapcase(), secret)
                )
                self.assertEqual(status, 400)
                self.assertEqual(payload["error"]["code"], "credential_in_url")
                self.assert_minimized(payload, secret, self.server.api_token)

        status, _headers, payload = self.request(
            "GET",
            "/v1/cards/%2e%2e/%2e%2e/secrets/api-token",
            headers={"Authorization": self.bearer},
        )
        self.assertEqual(status, 404)
        self.assertEqual(payload["error"]["code"], "card_not_found")
        self.assert_minimized(payload, self.server.api_token)

        status, _headers, payload = self.request(
            "GET", "/%2e%2e/%2e%2e/etc/passwd"
        )
        self.assertEqual(status, 404)
        self.assertEqual(payload["error"]["code"], "not_found")
        self.assert_minimized(payload, self.server.api_token)

        status, _headers, payload = self.request("GET", "/v1/cards/%5csecret")
        self.assertEqual(status, 400)
        self.assertEqual(payload["error"]["code"], "invalid_request_target")

    def test_bootstrap_is_one_time_memory_only_and_never_echoed_or_logged(self):
        captured = io.StringIO()
        with contextlib.redirect_stderr(captured):
            bootstrap = self.server.create_bootstrap()
            self.assertNotIn(
                bootstrap, self.server.auth_manager._bootstraps  # pylint: disable=protected-access
            )

            for path, headers in (
                ("/health", {}),
                ("/capabilities", {"Authorization": self.bearer}),
                ("/v1/status", {"Authorization": self.bearer}),
            ):
                status, _response_headers, payload = self.request(
                    "GET", path, headers=headers
                )
                self.assertEqual(status, 200)
                self.assert_minimized(payload, bootstrap, self.server.api_token)

            status, _response_headers, payload = self.request(
                "GET", "/health?bootstrap=" + bootstrap
            )
            self.assertEqual(status, 400)
            self.assertEqual(payload["error"]["code"], "credential_in_url")
            self.assert_minimized(payload, bootstrap, self.server.api_token)

            status, response_headers, payload = self.request(
                "POST",
                "/session/exchange",
                {"bootstrap": bootstrap},
                {"Origin": self.origin},
            )
            self.assertEqual(status, 200)
            self.assertIn("HttpOnly", response_headers["Set-Cookie"])
            self.assertIn("SameSite=Strict", response_headers["Set-Cookie"])
            csrf = payload["csrf_token"]
            self.assert_minimized(payload, bootstrap, self.server.api_token)

            status, _response_headers, payload = self.request(
                "POST",
                "/session/exchange",
                {"bootstrap": bootstrap},
                {"Origin": self.origin},
            )
            self.assertEqual(status, 401)
            self.assertEqual(payload["error"]["code"], "invalid_bootstrap")
            self.assert_minimized(payload, bootstrap, csrf, self.server.api_token)

        self.assertNotIn(bootstrap, captured.getvalue())
        self.assertNotIn(self.server.api_token, captured.getvalue())
        for path in Path(self.temporary.name).rglob("*"):
            if path.is_file() and not path.is_symlink():
                content = path.read_bytes()
                self.assertNotIn(bootstrap.encode("utf-8"), content, path.name)
                self.assertNotIn(csrf.encode("utf-8"), content, path.name)


class BrowserSessionClaimReleaseTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.html = (ROOT / "web" / "index.html").read_text(encoding="utf-8")
        cls.javascript = (ROOT / "web" / "app.js").read_text(encoding="utf-8")
        cls.styles = (ROOT / "web" / "styles.css").read_text(encoding="utf-8")

    def test_claim_form_is_accessible_nonpersistent_and_never_defaults_to_url(self):
        for token in (
            'id="session-claim" aria-labelledby="session-claim-title"',
            'id="session-claim-form" method="post" action="/session/exchange" autocomplete="off"',
            'id="session-claim-value" name="bootstrap" type="password" autocomplete="off"',
            'autocapitalize="none" spellcheck="false"',
            'aria-describedby="session-claim-help session-claim-state"',
            'id="session-claim-state" data-state="ready" role="status" aria-live="polite"',
            "Never append it to a URL",
        ):
            self.assertIn(token, self.html)
        self.assertNotIn("takeBootstrap", self.javascript)
        self.assertNotIn('values.get("bootstrap")', self.javascript)
        self.assertNotIn("#bootstrap", self.html + self.javascript)
        for forbidden in (
            "localStorage",
            "sessionStorage",
            "indexedDB",
            "document.cookie",
            "navigator.clipboard",
        ):
            self.assertNotIn(forbidden, self.javascript)
        self.assertIn('input.value = ""', self.javascript)
        self.assertIn("transient = null", self.javascript)
        self.assertIn("finally", self.javascript)
        self.assertIn(".session-claim[hidden]", self.styles)
        self.assertIn(".session-claim { grid-template-columns: 1fr; }", self.styles)
        forced = self.styles[self.styles.index("@media (forced-colors: active)") :]
        self.assertIn(".session-claim", forced)

    def test_query_fragment_scrub_and_claim_lifecycle_are_executable(self):
        source = self.javascript.split("\n(function () {", 1)[0]
        harness = source + r'''
const canary = %s;
const replacements = [];
const history = { replaceState: (_state, _title, url) => replacements.push(url) };
const query = HapaSession.scrubLocation(
  { pathname: "/", search: "?keep=one&BoOtStRaP=" + canary, hash: "#today" },
  history
);
const fragment = HapaSession.scrubLocation(
  { pathname: "/", search: "?keep=two", hash: "#bootstrap=" + canary },
  history
);
const safe = HapaSession.scrubLocation(
  { pathname: "/", search: "?keep=three", hash: "#today" },
  history
);
let successClears = 0;
let failureClears = 0;
let exchanged = false;
let replayCode = null;
(async () => {
  const result = await HapaSession.claim(
    canary,
    async (value) => { exchanged = value === canary; return { ok: true }; },
    () => { successClears += 1; }
  );
  try {
    await HapaSession.claim(
      canary,
      async () => { const error = new Error("invalid_bootstrap"); error.code = "invalid_bootstrap"; throw error; },
      () => { failureClears += 1; }
    );
  } catch (error) { replayCode = error.code; }
  process.stdout.write(JSON.stringify({
    query, fragment, safe, replacements, exchanged, resultOk: result.ok,
    successClears, failureClears, replayCode
  }));
})().catch((error) => { console.error(error); process.exit(1); });
''' % json.dumps(CANARY)
        result = subprocess.run(
            ["node"],
            input=harness,
            text=True,
            capture_output=True,
            cwd=ROOT,
            check=False,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        payload = json.loads(result.stdout)
        self.assertTrue(payload["query"]["unsafe"])
        self.assertTrue(payload["query"]["queryRejected"])
        self.assertEqual(payload["query"]["url"], "/?keep=one#today")
        self.assertTrue(payload["fragment"]["unsafe"])
        self.assertTrue(payload["fragment"]["fragmentRejected"])
        self.assertEqual(payload["fragment"]["url"], "/?keep=two")
        self.assertFalse(payload["safe"]["unsafe"])
        self.assertEqual(len(payload["replacements"]), 2)
        self.assertNotIn(CANARY, json.dumps(payload, sort_keys=True))
        self.assertTrue(payload["exchanged"])
        self.assertTrue(payload["resultOk"])
        self.assertEqual(payload["successClears"], 1)
        self.assertEqual(payload["failureClears"], 1)
        self.assertEqual(payload["replayCode"], "invalid_bootstrap")


if __name__ == "__main__":
    unittest.main()
