"""Hardened loopback HTTP adapter for :mod:`hapa_language.service`."""

from __future__ import annotations

import json
import hmac
import hashlib
import os
import re
import socket
import stat
import sys
import threading
import time
import uuid
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Tuple, Union
from urllib.parse import parse_qsl, unquote_to_bytes, urlsplit

from .auth import (
    AuthManager,
    AuthorizationError,
    LOCAL_UI_BOOTSTRAP_HEADER,
    reject_credentials_in_target,
    require_literal_loopback,
    validate_request_origin,
)
from .constants import DEFAULT_HOST, DEFAULT_PORT
from .constants import asset_root
from .documentation import DocumentationError, documentation_asset
from .service import HapaLanguageService, RecoveryServiceError, ServiceError
from .storage import StorageError


MAX_REQUEST_BODY = 512 * 1024
SECURITY_HEADERS = {
    "Cache-Control": "no-store",
    "Content-Security-Policy": "default-src 'none'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'",
    "Cross-Origin-Opener-Policy": "same-origin",
    "Cross-Origin-Resource-Policy": "same-origin",
    "Permissions-Policy": "camera=(), microphone=(self), geolocation=()",
    "Referrer-Policy": "no-referrer",
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
}
STATIC_CSP = "default-src 'self'; script-src 'self'; style-src 'self'; connect-src 'self'; img-src 'self' data:; media-src 'self' blob:; font-src 'self'; object-src 'none'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'"
_BAD_PERCENT = re.compile(r"%(?![0-9A-Fa-f]{2})")


def _selected_state_root(path: Union[str, Path]) -> Path:
    """Preserve and validate the selected final component before service setup."""

    selected = Path(os.path.abspath(os.fspath(Path(path).expanduser())))
    try:
        details = selected.lstat()
    except FileNotFoundError:
        return selected
    except OSError as exc:
        raise StorageError("state root is unsafe") from exc
    if stat.S_ISLNK(details.st_mode) or not stat.S_ISDIR(details.st_mode):
        raise StorageError("state root is unsafe")
    return selected


class RequestError(ValueError):
    def __init__(self, code: str, message: str, status: int = 400, *, close: bool = False) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.status = status
        self.close = close


def _json_pairs(pairs: List[Tuple[str, Any]]) -> Dict[str, Any]:
    value: Dict[str, Any] = {}
    for key, item in pairs:
        if key in value:
            raise ValueError("duplicate key")
        value[key] = item
    return value


def _nonfinite(_value: str) -> None:
    raise ValueError("non-finite number")


class HapaLanguageHTTPServer(ThreadingHTTPServer):
    """A threaded server that refuses every non-loopback bind address."""

    daemon_threads = True
    allow_reuse_address = False

    def __init__(
        self,
        server_address: Tuple[str, int],
        *,
        service: Optional[HapaLanguageService] = None,
        auth_manager: Optional[AuthManager] = None,
        state_root: Optional[Union[str, Path]] = None,
        data_root: Optional[Union[str, Path]] = None,
        lifecycle_info: Optional[Mapping[str, Any]] = None,
    ) -> None:
        host, port = server_address
        normalized = require_literal_loopback(host)
        if isinstance(port, bool) or not isinstance(port, int) or not (0 <= port <= 65535):
            raise ValueError("port must be between 0 and 65535")
        self.address_family = socket.AF_INET6 if ":" in normalized else socket.AF_INET
        selected_root = (
            _selected_state_root(state_root) if state_root is not None else None
        )
        self.service = service or HapaLanguageService(
            data_root=data_root, state_root=selected_root
        )
        root = selected_root if selected_root is not None else self.service.state_root
        super().__init__((normalized, port), HapaLanguageRequestHandler)
        self.bind_host = normalized
        self.bind_port = int(self.server_address[1])
        supplied_lifecycle = dict(lifecycle_info or {})
        self._lifecycle_instance_id = str(
            supplied_lifecycle.get("instance_id")
            or ("urn:hapa:language:server:" + str(uuid.uuid4()))
        )
        self._lifecycle_managed = supplied_lifecycle.get("managed") is True
        self._lifecycle_started_at = time.strftime(
            "%Y-%m-%dT%H:%M:%SZ", time.gmtime()
        )
        try:
            self.auth_manager = auth_manager or AuthManager(
                root, host=self.bind_host, port=self.bind_port
            )
            if (
                self.auth_manager.host != self.bind_host
                or self.auth_manager.port != self.bind_port
            ):
                raise ValueError("auth manager origin does not match server origin")
            self.service.start_current_refresh_worker_if_present()
            self.service.start_wiktionary_acquisition_worker_if_present()
        except Exception:
            self.server_close()
            raise

    def server_close(self) -> None:
        try:
            try:
                self.service.stop_wiktionary_acquisition_worker()
            finally:
                self.service.stop_current_refresh_worker()
        finally:
            super().server_close()

    @property
    def api_token(self) -> str:
        """Launcher/CLI authority; never exposed by an HTTP response."""

        return self.auth_manager.api_token

    def lifecycle_status(self) -> Dict[str, Any]:
        return {
            "ok": True,
            "schema_version": "hapa.language.server-lifecycle.v1",
            "status": "running",
            "managed": self._lifecycle_managed,
            "instance_id": self._lifecycle_instance_id,
            "pid": os.getpid(),
            "host": self.bind_host,
            "port": self.bind_port,
            "started_at": self._lifecycle_started_at,
        }

    def request_shutdown(self, instance_id: Any) -> Dict[str, Any]:
        if instance_id != self._lifecycle_instance_id:
            raise RequestError(
                "server_instance_mismatch",
                "server instance does not match the live process",
                409,
            )
        threading.Timer(0.05, self.shutdown).start()
        return {
            "ok": True,
            "status": "stopping",
            "instance_id": self._lifecycle_instance_id,
        }

    def handle_error(self, request: Any, client_address: Any) -> None:
        """Keep ordinary browser disconnects out of operator logs."""

        error = sys.exc_info()[1]
        if isinstance(error, (BrokenPipeError, ConnectionResetError)):
            return
        super().handle_error(request, client_address)


class HapaLanguageRequestHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = ""
    sys_version = ""

    @property
    def app_server(self) -> HapaLanguageHTTPServer:
        return self.server  # type: ignore[return-value]

    def log_message(self, _format: str, *args: Any) -> None:
        """Do not put request targets (which may be hostile) into stderr."""

    def send_error(
        self,
        code: int,
        message: Optional[str] = None,
        explain: Optional[str] = None,
    ) -> None:
        try:
            phrase = HTTPStatus(code).phrase
        except ValueError:
            phrase = "HTTP request rejected"
        self._write_error("http_request_rejected", phrase, code)

    def _write_json(
        self,
        status: int,
        value: Mapping[str, Any],
        *,
        headers: Optional[Mapping[str, str]] = None,
        body: bool = True,
    ) -> None:
        encoded = json.dumps(
            value, ensure_ascii=False, allow_nan=False, separators=(",", ":"), sort_keys=True
        ).encode("utf-8")
        self.send_response_only(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(encoded) if body else 0))
        for name, item in SECURITY_HEADERS.items():
            self.send_header(name, item)
        if headers:
            for name, item in headers.items():
                self.send_header(name, item)
        self.end_headers()
        if body and self.command != "HEAD":
            self.wfile.write(encoded)

    def _write_error(
        self,
        code: str,
        message: str,
        status: int,
        *,
        close: bool = False,
        stage: Optional[str] = None,
    ) -> None:
        if close:
            self.close_connection = True
        headers = {"WWW-Authenticate": "Bearer"} if status == 401 else None
        value: Dict[str, Any] = {
            "ok": False,
            "error": {"code": code, "message": message, "status": status},
        }
        if stage is not None:
            value["stage"] = stage
        self._write_json(
            status,
            value,
            headers=headers,
            body=self.command != "HEAD",
        )

    def _write_static(self, path: str) -> bool:
        files = {
            "/": ("index.html", "text/html; charset=utf-8"),
            "/index.html": ("index.html", "text/html; charset=utf-8"),
            "/styles.css": ("styles.css", "text/css; charset=utf-8"),
            "/app.js": ("app.js", "text/javascript; charset=utf-8"),
        }
        selected = files.get(path)
        if selected is None:
            return False
        file_path = asset_root("web") / selected[0]
        try:
            if file_path.is_symlink() or not file_path.is_file():
                raise OSError("static asset unavailable")
            encoded = file_path.read_bytes()
        except OSError:
            self._write_error("ui_unavailable", "interface asset is unavailable", 503)
            return True
        self.send_response_only(200)
        self.send_header("Content-Type", selected[1])
        self.send_header("Content-Length", str(len(encoded) if self.command != "HEAD" else 0))
        for name, item in SECURITY_HEADERS.items():
            self.send_header(name, STATIC_CSP if name == "Content-Security-Policy" else item)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(encoded)
        return True

    def _write_doc(self, path: str) -> bool:
        if path != "/docs" and not path.startswith(("/docs/", "/schemas/")):
            return False
        try:
            encoded, media_type = documentation_asset(path)
        except KeyError:
            return False
        except (DocumentationError, OSError):
            self._write_error("documentation_unavailable", "documentation is unavailable", 503)
            return True
        self.send_response_only(200)
        self.send_header("Content-Type", media_type)
        self.send_header("Content-Length", str(len(encoded) if self.command != "HEAD" else 0))
        for name, item in SECURITY_HEADERS.items():
            self.send_header(name, item)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(encoded)
        return True

    def _single_header(self, name: str, *, required: bool = False) -> Optional[str]:
        values = self.headers.get_all(name, [])
        if len(values) > 1:
            raise RequestError("ambiguous_headers", "request contains an ambiguous header")
        value = values[0] if values else None
        if required and (value is None or not value.strip()):
            raise RequestError("required_header", "request is missing a required header", 400)
        return value

    def _redirect_legacy_shell_credential_target(self) -> bool:
        """Discard an obsolete credential query on the browser shell.

        Credential query values are never consumed or reflected.  Other routes
        continue to reject them with a minimized JSON error; this narrow redirect
        lets an old root bookmark recover onto the current automatic-session UI.
        """

        if self.command != "GET" or _BAD_PERCENT.search(self.path):
            return False
        parsed = urlsplit(self.path)
        if (
            parsed.scheme
            or parsed.netloc
            or parsed.fragment
            or parsed.path != "/"
            or not parsed.query
        ):
            return False
        try:
            reject_credentials_in_target(self.path)
        except AuthorizationError as exc:
            if exc.code != "credential_in_url":
                raise
        else:
            return False

        host = self._single_header("Host", required=True)
        origin = self._single_header("Origin")
        validate_request_origin(
            host,
            origin,
            host=self.app_server.bind_host,
            port=self.app_server.bind_port,
            require_origin=False,
        )
        self.send_response_only(303)
        self.send_header("Location", "/")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", "0")
        for name, item in SECURITY_HEADERS.items():
            self.send_header(name, item)
        self.end_headers()
        return True

    def _metadata(self) -> Tuple[str, Optional[str], Optional[str], int]:
        reject_credentials_in_target(self.path)
        if _BAD_PERCENT.search(self.path):
            raise RequestError("invalid_request_target", "request target is invalid")
        parsed = urlsplit(self.path)
        if parsed.scheme or parsed.netloc or parsed.fragment or not parsed.path.startswith("/"):
            raise RequestError("invalid_request_target", "request target is invalid")
        try:
            path = unquote_to_bytes(parsed.path).decode("utf-8")
        except UnicodeError as exc:
            raise RequestError("invalid_request_target", "request target is invalid") from exc
        if any(ord(character) < 0x20 for character in path) or "\\" in path:
            raise RequestError("invalid_request_target", "request target is invalid")

        host = self._single_header("Host", required=True)
        origin = self._single_header("Origin")
        validate_request_origin(
            host,
            origin,
            host=self.app_server.bind_host,
            port=self.app_server.bind_port,
            require_origin=False,
        )

        if self.headers.get_all("Transfer-Encoding", []):
            raise RequestError(
                "transfer_encoding_rejected",
                "Transfer-Encoding is not supported",
                400,
                close=True,
            )
        lengths = self.headers.get_all("Content-Length", [])
        if len(lengths) > 1:
            raise RequestError("ambiguous_content_length", "Content-Length is ambiguous", close=True)
        if not lengths:
            length = 0
        elif not lengths[0].isdigit():
            raise RequestError("invalid_content_length", "Content-Length is invalid", close=True)
        else:
            length = int(lengths[0])
        if length > MAX_REQUEST_BODY:
            raise RequestError("request_too_large", "request body is too large", 413, close=True)
        if self.command in {"GET", "HEAD", "OPTIONS"} and length:
            raise RequestError("unexpected_body", "request method does not accept a body", close=True)
        return path, host, origin, length

    def _authorize(
        self,
        *,
        method: str,
        host: Optional[str],
        origin: Optional[str],
    ) -> None:
        authorization = self._single_header("Authorization")
        cookie = self._single_header("Cookie")
        if authorization:
            self.app_server.auth_manager.authorize_bearer(
                authorization, host_header=host, origin_header=origin
            )
            return
        self.app_server.auth_manager.authorize_browser(
            cookie,
            method=method,
            host_header=host,
            origin_header=origin,
            csrf_header=self._single_header("X-Hapa-CSRF"),
        )

    def _read_json(self, length: int) -> Dict[str, Any]:
        if length < 1:
            raise RequestError("body_required", "a JSON request body is required", 400)
        content_types = self.headers.get_all("Content-Type", [])
        if len(content_types) != 1:
            raise RequestError("json_content_type_required", "Content-Type must be application/json", 415)
        parts = [part.strip().lower() for part in content_types[0].split(";")]
        if parts[0] != "application/json" or any(
            part not in {"charset=utf-8", "charset=\"utf-8\""} for part in parts[1:]
        ):
            raise RequestError("json_content_type_required", "Content-Type must be application/json", 415)
        raw = self.rfile.read(length)
        if len(raw) != length:
            raise RequestError("incomplete_body", "request body is incomplete", 400, close=True)
        try:
            value = json.loads(
                raw.decode("utf-8"),
                object_pairs_hook=_json_pairs,
                parse_constant=_nonfinite,
            )
        except (UnicodeError, ValueError, json.JSONDecodeError) as exc:
            raise RequestError("invalid_json", "request body is not valid JSON", 400) from exc
        if not isinstance(value, dict):
            raise RequestError("invalid_json", "JSON request body must be an object", 400)
        return value

    def _query_parameters(self, allowed: Tuple[str, ...]) -> Dict[str, str]:
        """Parse one closed, duplicate-free query vocabulary."""

        parsed = urlsplit(self.path)
        if len(parsed.query) > 8192:
            raise RequestError("invalid_query", "query string is too long", 400)
        try:
            pairs = parse_qsl(
                parsed.query,
                keep_blank_values=True,
                strict_parsing=True,
                encoding="utf-8",
                errors="strict",
                max_num_fields=16,
            )
        except (UnicodeError, ValueError) as exc:
            raise RequestError("invalid_query", "query string is invalid", 400) from exc
        result: Dict[str, str] = {}
        for name, value in pairs:
            if name not in allowed:
                raise RequestError("invalid_query", "query contains an unsupported field", 400)
            if name in result:
                raise RequestError("invalid_query", "query contains a duplicate field", 400)
            result[name] = value
        return result

    @staticmethod
    def _query_int(
        parameters: Mapping[str, str], name: str, default: int
    ) -> int:
        value = parameters.get(name)
        if value is None:
            return default
        if not value.isdigit():
            raise RequestError("invalid_query", "%s must be an integer" % name, 400)
        return int(value)

    def _idempotency_key(self) -> str:
        value = self._single_header("Idempotency-Key")
        if value is None or not value.strip():
            raise RequestError(
                "idempotency_key_required",
                "Idempotency-Key is required for stored mutations",
                400,
            )
        if not re.fullmatch(r"[A-Za-z0-9._:-]{1,128}", value):
            raise RequestError(
                "invalid_idempotency_key",
                "Idempotency-Key must use 1-128 safe characters",
                400,
            )
        return value

    def _optional_idempotency_key(self) -> Optional[str]:
        value = self._single_header("Idempotency-Key")
        if value is None:
            return None
        if not value.strip():
            raise RequestError(
                "invalid_idempotency_key",
                "Idempotency-Key must use 1-128 safe characters",
                400,
            )
        if not re.fullmatch(r"[A-Za-z0-9._:-]{1,128}", value):
            raise RequestError(
                "invalid_idempotency_key",
                "Idempotency-Key must use 1-128 safe characters",
                400,
            )
        return value

    def _handle(self, method: str) -> None:
        try:
            if self._redirect_legacy_shell_credential_target():
                return
            path, host, origin, length = self._metadata()
            if method in {"GET", "HEAD"}:
                self._get(path, host, origin)
            elif method == "POST":
                self._post(path, host, origin, length)
            elif method == "OPTIONS":
                self._write_error("method_not_allowed", "OPTIONS is not supported", 405)
            elif path == "/capabilities" or path == "/v1" or path.startswith("/v1/"):
                self._authorize(method=method, host=host, origin=origin)
                self._write_error("method_not_allowed", "method is not allowed", 405, close=bool(length))
            else:
                self._write_error("method_not_allowed", "method is not allowed", 405, close=bool(length))
        except AuthorizationError as exc:
            self._write_error(
                exc.code,
                exc.message,
                exc.status,
                stage="auth" if exc.status == 401 else None,
            )
        except RecoveryServiceError as exc:
            self._write_json(exc.status, exc.payload)
        except ServiceError as exc:
            self._write_error(exc.code, exc.message, exc.status)
        except RequestError as exc:
            self._write_error(exc.code, exc.message, exc.status, close=exc.close)
        except (BrokenPipeError, ConnectionResetError):
            self.close_connection = True
        except Exception:
            self._write_error("internal_error", "request could not be completed", 500, close=True)

    def _get(self, path: str, host: Optional[str], origin: Optional[str]) -> None:
        if path == "/runtime/instance":
            challenge = self._single_header("X-Hapa-Challenge")
            if not isinstance(challenge, str) or not re.fullmatch(
                r"[0-9a-f]{64}", challenge
            ):
                self._write_error("not_found", "resource was not found", 404)
                return
            self._write_json(
                200,
                {
                    "ok": True,
                    "schema_version": "hapa.language.server-instance-probe.v1",
                    "proof": hmac.new(
                        self.app_server._lifecycle_instance_id.encode("utf-8"),
                        challenge.encode("ascii"),
                        hashlib.sha256,
                    ).hexdigest(),
                },
                body=self.command != "HEAD",
            )
            return
        if self._write_static(path):
            return
        if self._write_doc(path):
            return
        if path == "/health":
            self._write_json(200, self.app_server.service.health())
            return
        protected = path == "/capabilities" or path == "/v1" or path.startswith("/v1/")
        if protected:
            self._authorize(method="GET", host=host, origin=origin)
        if path in {"/capabilities", "/v1/capabilities"}:
            self._write_json(200, self.app_server.service.capabilities())
        elif path == "/v1/health":
            self._write_json(200, self.app_server.service.health())
        elif path == "/v1/status":
            self._write_json(200, self.app_server.service.status())
        elif path == "/v1/data-foundation/status":
            self._write_json(200, self.app_server.service.data_foundation_status())
        elif path == "/v1/data-foundation/hybrid-projection":
            self._write_json(
                200,
                self.app_server.service.data_foundation_hybrid_projection(),
            )
        elif path == "/v1/data-foundation/capacity-reservations":
            self._write_json(
                200,
                self.app_server.service.data_foundation_capacity_reservations(),
            )
        elif path == "/v1/data-foundation/current-refresh":
            self._write_json(
                200, self.app_server.service.data_foundation_current_refresh()
            )
        elif path == "/v1/data-foundation/wiktionary-acquisition":
            self._write_json(
                200,
                self.app_server.service.data_foundation_wiktionary_acquisition(),
            )
        elif path == "/v1/data-foundation/source-locks":
            self._write_json(
                200, self.app_server.service.data_foundation_source_locks()
            )
        elif path == "/v1/data-foundation/current-refresh/jobs":
            parameters = self._query_parameters(("limit",))
            self._write_json(
                200,
                self.app_server.service.current_refresh_jobs(
                    limit=self._query_int(parameters, "limit", 50)
                ),
            )
        elif path.startswith("/v1/data-foundation/current-refresh/jobs/"):
            if urlsplit(self.path).query:
                self._query_parameters(())
            job_id = path[len("/v1/data-foundation/current-refresh/jobs/") :]
            if not job_id or "/" in job_id:
                raise RequestError("not_found", "resource was not found", 404)
            self._write_json(
                200, self.app_server.service.current_refresh_job(job_id)
            )
        elif path == "/v1/data-foundation/wiktionary-acquisition/jobs":
            parameters = self._query_parameters(("limit",))
            self._write_json(
                200,
                self.app_server.service.wiktionary_acquisition_jobs(
                    limit=self._query_int(parameters, "limit", 50)
                ),
            )
        elif path.startswith(
            "/v1/data-foundation/wiktionary-acquisition/jobs/"
        ):
            if urlsplit(self.path).query:
                self._query_parameters(())
            job_id = path[
                len("/v1/data-foundation/wiktionary-acquisition/jobs/") :
            ]
            if not job_id or "/" in job_id:
                raise RequestError("not_found", "resource was not found", 404)
            self._write_json(
                200, self.app_server.service.wiktionary_acquisition_job(job_id)
            )
        elif path == "/v1/data-foundation/catalog":
            self._write_json(200, self.app_server.service.data_foundation_catalog())
        elif path == "/v1/data-foundation/jobs":
            parameters = self._query_parameters(("limit",))
            self._write_json(
                200,
                self.app_server.service.data_foundation_jobs(
                    limit=self._query_int(parameters, "limit", 50)
                ),
            )
        elif path == "/v1/lexicon/search":
            parameters = self._query_parameters(
                ("q", "language", "target_language", "match", "limit", "cursor")
            )
            if not parameters.get("q") or not parameters.get("language"):
                raise RequestError(
                    "invalid_query", "q and language are required", 400
                )
            self._write_json(
                200,
                self.app_server.service.lexicon_search(
                    query=parameters["q"],
                    language=parameters["language"],
                    target_language=parameters.get("target_language") or None,
                    match=parameters.get("match", "prefix"),
                    limit=self._query_int(parameters, "limit", 25),
                    cursor=parameters.get("cursor") or None,
                ),
            )
        elif path == "/v1/opportunities":
            parameters = self._query_parameters(
                (
                    "source_language",
                    "target_language",
                    "truth_status",
                    "review_status",
                    "triage_status",
                    "limit",
                    "cursor",
                )
            )
            self._write_json(
                200,
                self.app_server.service.opportunities(
                    source_language=parameters.get("source_language") or None,
                    target_language=parameters.get("target_language") or None,
                    truth_status=parameters.get("truth_status") or None,
                    review_status=parameters.get("review_status") or None,
                    triage_status=parameters.get("triage_status") or None,
                    limit=self._query_int(parameters, "limit", 25),
                    cursor=parameters.get("cursor") or None,
                ),
            )
        elif path.startswith("/v1/opportunities/") and path != "/v1/opportunities/":
            self._write_json(
                200,
                self.app_server.service.opportunity(
                    path[len("/v1/opportunities/") :]
                ),
            )
        elif path == "/v1/server/status":
            self._write_json(200, self.app_server.lifecycle_status())
        elif path == "/v1/readiness":
            result = self.app_server.service.readiness()
            self._write_json(200 if result["ok"] else 503, result)
        elif path == "/v1/cards":
            self._write_json(200, self.app_server.service.cards())
        elif path == "/v1/card-plane/status":
            self._write_json(200, self.app_server.service.card_plane_status())
        elif path == "/v1/card-plane/delivery-eligibility":
            self._write_json(
                200,
                self.app_server.service.card_plane_delivery_eligibility(),
            )
        elif path == "/v1/card-plane/export":
            self._write_json(200, self.app_server.service.card_plane_export())
        elif path.startswith("/v1/cards/") and path != "/v1/cards/":
            suffix = path[len("/v1/cards/") :]
            if suffix.endswith("/graph"):
                self._write_json(200, self.app_server.service.graph(suffix[:-len("/graph")]))
            else:
                self._write_json(200, self.app_server.service.card(suffix))
        elif path == "/v1/routes":
            self._write_json(200, self.app_server.service.routes())
        elif path == "/v1/sources":
            self._write_json(200, self.app_server.service.sources())
        elif path.startswith("/v1/graph/") and path != "/v1/graph/":
            self._write_json(200, self.app_server.service.graph(path[len("/v1/graph/") :]))
        elif path in {"/v1/profile", "/v1/learner/profile"}:
            self._write_json(200, self.app_server.service.profile())
        elif path in {"/v1/progress", "/v1/learner/progress"}:
            self._write_json(200, self.app_server.service.progress())
        elif path.startswith("/v1/lessons/") and path != "/v1/lessons/":
            self._write_json(
                200,
                self.app_server.service.lesson(path[len("/v1/lessons/") :]),
            )
        elif path == "/v1/reviews":
            self._write_json(200, self.app_server.service.reviews())
        elif path == "/v1/contributions":
            self._write_json(200, self.app_server.service.contributions())
        elif path == "/v1/governance/review-cases":
            self._write_json(
                200, self.app_server.service.governance_review_cases()
            )
        elif path == "/v1/learning-intelligence":
            self._write_json(200, self.app_server.service.learning_intelligence())
        elif path == "/v1/recommendations/policy":
            self._write_json(200, self.app_server.service.recommendation_policy())
        elif path == "/v1/lineage/conflicts":
            self._write_json(200, self.app_server.service.lineage_conflicts())
        elif path.startswith("/v1/lineage/conflicts/") and path != "/v1/lineage/conflicts/":
            self._write_json(
                200,
                self.app_server.service.lineage_conflict(
                    path[len("/v1/lineage/conflicts/") :]
                ),
            )
        elif path == "/v1/lineage/actions":
            self._write_json(200, self.app_server.service.lineage_actions())
        elif path == "/v1/lineage/trust":
            self._write_json(200, self.app_server.service.lineage_trust())
        elif path == "/v1/events/verify":
            result = self.app_server.service.verify_events()
            self._write_json(200 if result["ok"] else 409, result)
        elif path in {"/v1/interchange/export", "/v1/export/jsonld", "/v1/export"}:
            self._write_json(200, self.app_server.service.export_jsonld())
        elif path in {"/v1/sync/status", "/v1/sync"}:
            self._write_json(200, self.app_server.service.sync_status())
        elif path == "/v1/sync/doctor":
            self._write_json(200, self.app_server.service.sync_doctor())
        elif path == "/v1/sync/recovery":
            self._write_json(200, self.app_server.service.recovery_status())
        elif path == "/v1/sync/snapshots":
            self._write_json(200, self.app_server.service.recovery_snapshots())
        elif path.startswith("/v1/sync/snapshots/") and path != "/v1/sync/snapshots/":
            self._write_json(
                200,
                self.app_server.service.recovery_snapshot(
                    path[len("/v1/sync/snapshots/") :]
                ),
            )
        elif path in {"/v1/backup/status", "/v1/backup"}:
            self._write_json(200, self.app_server.service.backup_status())
        else:
            self._write_error("not_found", "resource was not found", 404)

    def _post(
        self,
        path: str,
        host: Optional[str],
        origin: Optional[str],
        length: int,
    ) -> None:
        if path == "/session/bootstrap":
            if length:
                raise RequestError(
                    "invalid_bootstrap_request",
                    "automatic session bootstrap does not accept a request body",
                    400,
                    close=True,
                )
            bundle = self.app_server.auth_manager.establish_local_ui_session(
                cookie_header=self._single_header("Cookie"),
                host_header=host,
                origin_header=origin,
                fetch_site_header=self._single_header("Sec-Fetch-Site"),
                intent_header=self._single_header(LOCAL_UI_BOOTSTRAP_HEADER),
            )
            headers = {"Set-Cookie": bundle.cookie} if bundle.cookie else None
            self._write_json(
                200,
                {
                    "ok": True,
                    "auth_method": "same_origin_session",
                    "session_state": "resumed" if bundle.resumed else "created",
                    "csrf_token": bundle.csrf_token,
                    "expires_at": bundle.expires_at,
                },
                headers=headers,
            )
            return
        if path == "/capabilities" or path == "/v1" or path.startswith("/v1/"):
            self._authorize(method="POST", host=host, origin=origin)
            command = self._read_json(length)
            service = self.app_server.service
            if path == "/v1/data-foundation/wiktionary-acquisition/jobs":
                key = (
                    self._optional_idempotency_key()
                    if command.get("dry_run") is True
                    else self._idempotency_key()
                )
                result = service.wiktionary_acquisition_job_submit(
                    command, key, start_worker=True
                )
                self._write_json(200 if result.get("dry_run") is True else 202, result)
                return
            wiktionary_action_prefix = (
                "/v1/data-foundation/wiktionary-acquisition/jobs/"
            )
            if path.startswith(wiktionary_action_prefix) and path.endswith("/actions"):
                job_id = path[len(wiktionary_action_prefix) : -len("/actions")]
                if not job_id or "/" in job_id:
                    raise RequestError("not_found", "resource was not found", 404)
                result = service.wiktionary_acquisition_job_action(
                    job_id,
                    command,
                    (
                        self._optional_idempotency_key()
                        if command.get("dry_run") is True
                        else self._idempotency_key()
                    ),
                    start_worker=True,
                )
                self._write_json(200 if result.get("dry_run") is True else 202, result)
                return
            if path == "/v1/data-foundation/current-refresh/jobs":
                key = (
                    self._optional_idempotency_key()
                    if command.get("dry_run") is True
                    else self._idempotency_key()
                )
                result = service.current_refresh_job_submit(
                    command, key, start_worker=True
                )
                self._write_json(200 if result.get("dry_run") is True else 202, result)
                return
            job_action_prefix = "/v1/data-foundation/current-refresh/jobs/"
            if path.startswith(job_action_prefix) and path.endswith("/actions"):
                job_id = path[len(job_action_prefix) : -len("/actions")]
                if not job_id or "/" in job_id:
                    raise RequestError("not_found", "resource was not found", 404)
                result = service.current_refresh_job_action(
                    job_id,
                    command,
                    (
                        self._optional_idempotency_key()
                        if command.get("dry_run") is True
                        else self._idempotency_key()
                    ),
                    start_worker=True,
                )
                self._write_json(200 if result.get("dry_run") is True else 202, result)
                return
            if path == "/v1/card-plane/stage":
                key = (
                    "api.card-plane.stage.dry-run"
                    if command.get("dry_run") is True
                    else self._idempotency_key()
                )
                self._write_json(
                    200,
                    service.card_plane_stage(command, key),
                )
                return
            if path == "/v1/card-plane/acknowledge":
                key = (
                    "api.card-plane.acknowledge.dry-run"
                    if command.get("dry_run") is True
                    else self._idempotency_key()
                )
                self._write_json(
                    200,
                    service.card_plane_acknowledge(
                        command, key
                    ),
                )
                return
            if path == "/v1/server/bootstrap":
                if command:
                    raise RequestError("invalid_request", "server bootstrap command must be empty", 400)
                value = self.app_server.lifecycle_status()
                value.update(
                    {
                        "browser_session_bootstrap": "automatic_same_origin",
                        "manual_bootstrap_required": False,
                        "url": "http://%s:%d/"
                        % (self.app_server.bind_host, self.app_server.bind_port),
                    }
                )
                self._write_json(200, value)
                return
            if path == "/v1/server/stop":
                if set(command) != {"instance_id"}:
                    raise RequestError(
                        "invalid_request",
                        "server stop command requires only instance_id",
                        400,
                    )
                result = self.app_server.request_shutdown(command.get("instance_id"))
                self._write_json(202, result)
                return
            if path == "/v1/opportunities/discover":
                key = (
                    self._optional_idempotency_key()
                    if command.get("dry_run") is True
                    else self._idempotency_key()
                )
                self._write_json(
                    200,
                    service.opportunity_discover(command, key),
                )
                return
            if path == "/v1/opportunities/rank":
                self._write_json(200, service.opportunity_rank(command))
                return
            if path == "/v1/full-data-backup/create":
                key = (
                    self._optional_idempotency_key()
                    if command.get("dry_run") is True
                    else self._idempotency_key()
                )
                self._write_json(
                    200, service.full_data_backup_create(command, key)
                )
                return
            if path == "/v1/full-data-backup/verify":
                result = service.full_data_backup_verify(command)
                self._write_json(200 if result.get("ok") else 409, result)
                return
            opportunity_action = re.fullmatch(
                r"/v1/opportunities/(.+)/(triage|mark|draft)", path
            )
            if opportunity_action is not None:
                opportunity_id, action = opportunity_action.groups()
                dry_run = command.get("dry_run") is True
                key = (
                    self._optional_idempotency_key()
                    if dry_run
                    else self._idempotency_key()
                )
                if dry_run and key is None and action == "triage":
                    key = "api.opportunity.triage.dry-run"
                method = getattr(service, "opportunity_%s" % action)
                self._write_json(200, method(opportunity_id, command, key))
                return
            if path == "/v1/recommendations/preview":
                self._write_json(200, service.recommendation_preview(command))
                return
            if path == "/v1/lineage/actions":
                self._write_json(
                    200,
                    service.lineage_action_create(
                        command, self._idempotency_key()
                    ),
                )
                return
            if path == "/v1/lineage/publish":
                self._write_json(
                    200,
                    service.lineage_publish(command, self._idempotency_key()),
                )
                return
            if path == "/v1/lineage/trust":
                self._write_json(
                    200,
                    service.lineage_trust_set(
                        command, self._idempotency_key()
                    ),
                )
                return
            recovery_actions = {
                "/v1/sync/snapshots/verify": "verify",
                "/v1/sync/materialize": "materialize",
                "/v1/sync/recovery/retry": "retry",
                "/v1/sync/recovery/rebase": "rebase",
                "/v1/sync/recovery/discard": "discard",
            }
            recovery_action = recovery_actions.get(path)
            if recovery_action is not None:
                self._write_json(
                    200,
                    service.recovery_dispatch(
                        recovery_action,
                        command,
                        self._idempotency_key(),
                    ),
                )
                return
            sync_actions = {
                "/v1/sync/init": ("init", True),
                "/v1/sync/catalog": ("catalog", False),
                "/v1/sync/select": ("select", True),
                "/v1/sync/append": ("append", True),
                "/v1/sync/verify": ("verify", False),
                "/v1/sync/inspect": ("inspect", False),
                "/v1/sync/push": ("push", True),
                "/v1/sync/pull": ("pull", True),
            }
            sync_action = sync_actions.get(path)
            if sync_action is not None:
                name, mutation = sync_action
                method = getattr(service, "sync_%s" % name)
                if mutation:
                    key = (
                        "api.sync.%s.dry-run" % name
                        if command.get("dry_run") is True
                        else self._idempotency_key()
                    )
                    result = method(command, key)
                else:
                    result = method(command)
                self._write_json(200, result)
                return
            if path in {
                "/v1/interchange/import/verify",
                "/v1/import/jsonld/verify",
                "/v1/import/verify",
            }:
                self._write_json(200, service.verify_jsonld_import(command))
                return
            if path == "/v1/backup/create":
                key = (
                    "api.backup.dry-run"
                    if command.get("dry_run") is True
                    else self._idempotency_key()
                )
                self._write_json(200, service.backup_create(command, key))
                return
            if path == "/v1/backup/verify":
                result = service.backup_verify(command)
                self._write_json(200 if result.get("ok") else 409, result)
                return
            if path == "/v1/backup/restore":
                result = service.backup_restore(command)
                self._write_json(200 if result.get("ok") else 409, result)
                return
            if path == "/v1/trajectories/project":
                self._write_json(200, service.trajectory_project(command))
                return
            if path in {
                "/v1/trajectories/hypotheses/propose",
                "/v1/trajectories/hypotheses/revise",
            }:
                dry_run = command.pop("dry_run", False)
                if not isinstance(dry_run, bool):
                    raise RequestError(
                        "invalid_request", "dry_run must be a boolean", 400
                    )
                action = "propose" if path.endswith("/propose") else "revise"
                if dry_run:
                    result = service.trajectory_dry_run(
                        action, command, self._optional_idempotency_key()
                    )
                elif action == "propose":
                    result = service.trajectory_hypothesis_propose(
                        command, self._idempotency_key()
                    )
                else:
                    result = service.trajectory_hypothesis_revise(
                        command, self._idempotency_key()
                    )
                self._write_json(200, result)
                return
            learning_actions = {
                "/v1/learning-intelligence/consent": ("consent", "learning_consent"),
                "/v1/learning-intelligence/aggregates/derive": ("derive", "learning_aggregate_derive"),
                "/v1/learning-intelligence/aggregates/withdraw": ("withdraw", "learning_aggregate_withdraw"),
                "/v1/learning-intelligence/lesson-revisions/propose": ("propose", "lesson_revision_propose"),
                "/v1/learning-intelligence/lesson-revisions/review": ("review", "lesson_revision_review"),
            }
            learning_action = learning_actions.get(path)
            if learning_action is not None:
                action, method_name = learning_action
                dry_run = command.pop("dry_run", False)
                if not isinstance(dry_run, bool):
                    raise RequestError("invalid_request", "dry_run must be a boolean", 400)
                if dry_run:
                    result = service.learning_intelligence_dry_run(
                        action, command, self._optional_idempotency_key()
                    )
                else:
                    result = getattr(service, method_name)(
                        command, self._idempotency_key()
                    )
                self._write_json(200, result)
                return
            if path == "/v1/learning-intelligence/lesson-selection":
                self._write_json(200, service.learning_lesson_select(command))
                return
            if path == "/v1/governance/review-cases/open":
                dry_run = command.pop("dry_run", False)
                if not isinstance(dry_run, bool):
                    raise RequestError(
                        "invalid_request", "dry_run must be a boolean", 400
                    )
                self._write_json(
                    200,
                    (
                        service.governance_dry_run(
                            "open", command, self._optional_idempotency_key()
                        )
                        if dry_run
                        else service.governance_review_case_open(
                            command, self._idempotency_key()
                        )
                    ),
                )
                return
            if path == "/v1/governance/review-cases/actions":
                dry_run = command.pop("dry_run", False)
                if not isinstance(dry_run, bool):
                    raise RequestError(
                        "invalid_request", "dry_run must be a boolean", 400
                    )
                self._write_json(
                    200,
                    (
                        service.governance_dry_run(
                            "action", command, self._optional_idempotency_key()
                        )
                        if dry_run
                        else service.governance_review_action_append(
                            command, self._idempotency_key()
                        )
                    ),
                )
                return
            if path == "/v1/governance/curated-views/project":
                self._write_json(200, service.governance_curated_view(command))
                return
            mutation_paths = {
                "/v1/profile/onboarding",
                "/v1/profile/consent",
                "/v1/lessons/start", "/v1/lesson/start",
                "/v1/lessons/step", "/v1/lesson/step",
                "/v1/lessons/complete", "/v1/lesson/complete",
                "/v1/practice",
                "/v1/contributions/propose", "/v1/contribution/propose",
                "/v1/contributions/review", "/v1/contribution/review",
            }
            dynamic_review = path.startswith("/v1/contributions/") and path.endswith("/review")
            if path not in mutation_paths and not dynamic_review:
                self._write_error("method_not_allowed", "method is not allowed", 405)
                return
            key = self._idempotency_key()
            if path == "/v1/profile/onboarding":
                result = service.profile_onboard(command, key)
            elif path == "/v1/profile/consent":
                result = service.profile_consent(command, key)
            elif path in {"/v1/lessons/start", "/v1/lesson/start"}:
                result = service.lesson_start(command, key)
            elif path in {"/v1/lessons/step", "/v1/lesson/step"}:
                result = service.lesson_step(command, key)
            elif path in {"/v1/lessons/complete", "/v1/lesson/complete"}:
                result = service.lesson_complete(command, key)
            elif path == "/v1/practice":
                result = service.practice(command, key)
            elif path in {"/v1/contributions/propose", "/v1/contribution/propose"}:
                result = service.contribution_propose(command, key)
            elif path in {"/v1/contributions/review", "/v1/contribution/review"}:
                result = service.contribution_review(command, key)
            elif dynamic_review:
                command = dict(command)
                command.setdefault(
                    "contribution_id",
                    path[len("/v1/contributions/") : -len("/review")],
                )
                result = service.contribution_review(command, key)
            else:
                self._write_error("method_not_allowed", "method is not allowed", 405)
                return
            self._write_json(200, result)
            return
        self._write_error("not_found", "resource was not found", 404, close=bool(length))

    def do_GET(self) -> None:
        self._handle("GET")

    def do_HEAD(self) -> None:
        self._handle("HEAD")

    def do_POST(self) -> None:
        self._handle("POST")

    def do_PUT(self) -> None:
        self._handle("PUT")

    def do_PATCH(self) -> None:
        self._handle("PATCH")

    def do_DELETE(self) -> None:
        self._handle("DELETE")

    def do_OPTIONS(self) -> None:
        self._handle("OPTIONS")

    def do_TRACE(self) -> None:
        self._handle("TRACE")

    def do_CONNECT(self) -> None:
        self._handle("CONNECT")


def create_server(
    host: str = DEFAULT_HOST,
    port: int = DEFAULT_PORT,
    *,
    service: Optional[HapaLanguageService] = None,
    auth_manager: Optional[AuthManager] = None,
    state_root: Optional[Union[str, Path]] = None,
    data_root: Optional[Union[str, Path]] = None,
    lifecycle_info: Optional[Mapping[str, Any]] = None,
) -> HapaLanguageHTTPServer:
    return HapaLanguageHTTPServer(
        (host, port),
        service=service,
        auth_manager=auth_manager,
        state_root=state_root,
        data_root=data_root,
        lifecycle_info=lifecycle_info,
    )


make_server = create_server


def serve(
    host: str = DEFAULT_HOST,
    port: int = DEFAULT_PORT,
    *,
    state_root: Optional[Union[str, Path]] = None,
    data_root: Optional[Union[str, Path]] = None,
) -> None:
    server = create_server(host, port, state_root=state_root, data_root=data_root)
    try:
        server.serve_forever()
    finally:
        server.server_close()


run_server = serve
