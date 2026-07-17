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
from hapa_language.service import HapaLanguageService, ROUTE_INVENTORY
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

    def bootstrap_session(self, cookie=None):
        request_headers = {
            "Origin": self.origin,
            "Sec-Fetch-Site": "same-origin",
            "X-Hapa-Bootstrap": "first-party-ui-v1",
        }
        if cookie:
            request_headers["Cookie"] = cookie
        status, headers, payload = self.request(
            "POST",
            "/session/bootstrap",
            headers=request_headers,
        )
        self.assertEqual(status, 200)
        return (
            headers["Set-Cookie"].split(";", 1)[0]
            if "Set-Cookie" in headers
            else cookie,
            payload["csrf_token"],
            headers,
            payload,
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
        cookie, csrf, _session_headers, _session_payload = self.bootstrap_session()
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
                self.assert_minimized(payload, csrf, self.server.api_token)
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
                self.assert_minimized(payload, csrf, self.server.api_token)
            with self.subTest(path=path, gate="csrf"):
                status, _headers, payload = self.request(
                    "POST",
                    path,
                    {},
                    {"Cookie": cookie, "Origin": self.origin},
                )
                self.assertEqual(status, 403)
                self.assertEqual(payload["error"]["code"], "csrf_required")
                self.assert_minimized(payload, csrf, self.server.api_token)
        self.assertEqual(self.histories(), before)

    def test_every_advertised_stored_mutation_requires_safe_idempotency_key(self):
        canonical_paths = tuple(
            sorted(
                path
                for method, path, auth, mutation, _status in ROUTE_INVENTORY
                if method == "POST"
                and auth == "protected"
                and mutation is True
                and path.startswith("/v1/")
            )
        )
        advertised_paths = tuple(
            sorted(
                row["path"]
                for row in self.server.service.routes()["routes"]
                if row["method"] == "POST"
                and row["auth"] == "protected"
                and row["mutation"] is True
                and row["path"].startswith("/v1/")
            )
        )
        self.assertTrue(canonical_paths)
        self.assertEqual(len(canonical_paths), len(set(canonical_paths)))
        self.assertEqual(advertised_paths, canonical_paths)
        before = self.histories()
        for path in canonical_paths:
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

    def test_automatic_session_bootstrap_is_first_party_resumable_and_never_persisted(self):
        captured = io.StringIO()
        with contextlib.redirect_stderr(captured):
            for path, headers in (
                ("/health", {}),
                ("/capabilities", {"Authorization": self.bearer}),
                ("/v1/status", {"Authorization": self.bearer}),
            ):
                status, _response_headers, payload = self.request(
                    "GET", path, headers=headers
                )
                self.assertEqual(status, 200)
                self.assert_minimized(payload, self.server.api_token)

            url_canary = CANARY + "_AUTOMATIC_BOOTSTRAP"
            status, _response_headers, payload = self.request(
                "GET", "/health?bootstrap=" + url_canary
            )
            self.assertEqual(status, 400)
            self.assertEqual(payload["error"]["code"], "credential_in_url")
            self.assert_minimized(payload, url_canary, self.server.api_token)

            base_headers = {
                "Origin": self.origin,
                "Sec-Fetch-Site": "same-origin",
                "X-Hapa-Bootstrap": "first-party-ui-v1",
            }
            denials = (
                ("missing_origin", {"Sec-Fetch-Site": "same-origin", "X-Hapa-Bootstrap": "first-party-ui-v1"}, "origin_required"),
                ("wrong_origin", dict(base_headers, Origin="http://127.0.0.1:9999"), "invalid_origin"),
                ("missing_fetch_site", {"Origin": self.origin, "X-Hapa-Bootstrap": "first-party-ui-v1"}, "bootstrap_unavailable"),
                ("cross_site", dict(base_headers, **{"Sec-Fetch-Site": "cross-site"}), "bootstrap_unavailable"),
                ("missing_intent", {"Origin": self.origin, "Sec-Fetch-Site": "same-origin"}, "bootstrap_unavailable"),
                ("wrong_intent", dict(base_headers, **{"X-Hapa-Bootstrap": "first-party-ui-v0"}), "bootstrap_unavailable"),
            )
            for label, request_headers, error_code in denials:
                with self.subTest(label=label):
                    status, _headers, payload = self.request(
                        "POST", "/session/bootstrap", headers=request_headers
                    )
                    self.assertEqual(status, 403)
                    self.assertEqual(payload["error"]["code"], error_code)
                    self.assert_minimized(payload, self.server.api_token)

            status, response_headers, payload = self.request(
                "POST",
                "/session/bootstrap",
                headers=base_headers,
            )
            self.assertEqual(status, 200)
            self.assertEqual(payload["auth_method"], "same_origin_session")
            self.assertEqual(payload["session_state"], "created")
            self.assertEqual(
                set(payload),
                {"ok", "auth_method", "session_state", "csrf_token", "expires_at"},
            )
            self.assertIn("HttpOnly", response_headers["Set-Cookie"])
            self.assertIn("SameSite=Strict", response_headers["Set-Cookie"])
            self.assertFalse(
                any(name.lower().startswith("access-control-") for name in response_headers)
            )
            cookie = response_headers["Set-Cookie"].split(";", 1)[0]
            session_token = cookie.split("=", 1)[1]
            csrf = payload["csrf_token"]
            self.assert_minimized(payload, session_token, self.server.api_token)

            status, resumed_headers, resumed = self.request(
                "POST",
                "/session/bootstrap",
                headers=dict(base_headers, Cookie=cookie),
            )
            self.assertEqual(status, 200)
            self.assertEqual(resumed["session_state"], "resumed")
            self.assertEqual(resumed["csrf_token"], csrf)
            self.assertEqual(resumed["expires_at"], payload["expires_at"])
            self.assertNotIn("Set-Cookie", resumed_headers)
            self.assert_minimized(resumed, session_token, self.server.api_token)

            status, _headers, invalid_body = self.request(
                "POST", "/session/bootstrap", {}, base_headers
            )
            self.assertEqual(status, 400)
            self.assertEqual(
                invalid_body["error"]["code"], "invalid_bootstrap_request"
            )

        self.assertNotIn(csrf, captured.getvalue())
        self.assertNotIn(session_token, captured.getvalue())
        self.assertNotIn(self.server.api_token, captured.getvalue())
        for path in Path(self.temporary.name).rglob("*"):
            if path.is_file() and not path.is_symlink():
                content = path.read_bytes()
                self.assertNotIn(csrf.encode("utf-8"), content, path.name)
                self.assertNotIn(session_token.encode("utf-8"), content, path.name)
                self.assertNotIn(url_canary.encode("utf-8"), content, path.name)


class BrowserSessionConnectionReleaseTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.html = (ROOT / "web" / "index.html").read_text(encoding="utf-8")
        cls.javascript = (ROOT / "web" / "app.js").read_text(encoding="utf-8")
        cls.styles = (ROOT / "web" / "styles.css").read_text(encoding="utf-8")

    def test_automatic_connection_is_accessible_nonpersistent_and_has_no_secret_input(self):
        for token in (
            'id="session-connect" aria-labelledby="session-connect-title"',
            'id="session-connect-retry" type="button"',
            'aria-describedby="session-connect-help session-connect-state"',
            'id="session-connect-state" data-state="ready" role="status" aria-live="polite"',
            "There is no code to find, copy, paste, or store.",
        ):
            self.assertIn(token, self.html)
        self.assertIn('sessionBootstrap: "/session/bootstrap"', self.javascript)
        self.assertIn('"X-Hapa-Bootstrap": "first-party-ui-v1"', self.javascript)
        self.assertIn("state.csrf =", self.javascript)
        self.assertNotIn("/session/exchange", self.html + self.javascript)
        self.assertNotIn('id="session-claim-form"', self.html)
        self.assertNotIn('id="session-claim-value"', self.html)
        self.assertNotIn('name="bootstrap"', self.html)
        for forbidden in (
            "localStorage",
            "sessionStorage",
            "indexedDB",
            "document.cookie",
            "navigator.clipboard",
        ):
            self.assertNotIn(forbidden, self.javascript)
        self.assertIn("finally", self.javascript)
        self.assertIn(".session-connect[hidden]", self.styles)
        self.assertIn(".session-connect { grid-template-columns: 1fr; }", self.styles)
        forced = self.styles[self.styles.index("@media (forced-colors: active)") :]
        self.assertIn(".session-connect", forced)

    def test_query_fragment_scrub_remains_executable_without_secret_exchange(self):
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
process.stdout.write(JSON.stringify({ query, fragment, safe, replacements }));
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


if __name__ == "__main__":
    unittest.main()
