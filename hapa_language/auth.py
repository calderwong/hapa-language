"""Loopback authority, automatic browser sessions, and CSRF helpers.

The service layer owns HTTP parsing.  This module owns the security decisions so
API, tests, and future adapters all apply the same exact Host/Origin and token
rules.  Secrets are persisted atomically with owner-only permissions and are
never accepted from a request target or exposed to browser JavaScript.
"""

import base64
import hashlib
import hmac
import ipaddress
import json
import os
import secrets
import stat
import threading
import time
from dataclasses import dataclass
from http.cookies import SimpleCookie
from pathlib import Path
from typing import Any, Callable, Dict, Mapping, Optional, Tuple, Union
from urllib.parse import parse_qsl, urlsplit

from .constants import DEFAULT_HOST, DEFAULT_PORT


SESSION_COOKIE = "hapa_language_session"
CSRF_HEADER = "X-Hapa-CSRF"
LOCAL_UI_BOOTSTRAP_HEADER = "X-Hapa-Bootstrap"
LOCAL_UI_BOOTSTRAP_INTENT = "first-party-ui-v1"
UNSAFE_METHODS = frozenset({"POST", "PUT", "PATCH", "DELETE"})
SENSITIVE_QUERY_NAMES = frozenset(
    {
        "access_token",
        "api_token",
        "authorization",
        "bearer",
        "bootstrap",
        "csrf",
        "session",
        "token",
    }
)


class AuthorizationError(PermissionError):
    """A structured denial safe to translate to an HTTP error."""

    def __init__(self, code: str, message: str, status: int = 401) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.status = status

    def as_dict(self) -> Dict[str, Any]:
        return {"code": self.code, "message": self.message, "status": self.status}


@dataclass(frozen=True)
class AuthContext:
    authority: str
    subject: str
    scope: str
    session_id: Optional[str] = None


@dataclass(frozen=True)
class SessionBundle:
    cookie: str
    csrf_token: str
    expires_at: int
    session_id: str
    resumed: bool = False


def _b64url(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _b64url_decode(value: str) -> bytes:
    padding = "=" * (-len(value) % 4)
    return base64.urlsafe_b64decode((value + padding).encode("ascii"))


def _unsafe_secret_path() -> None:
    raise AuthorizationError(
        "unsafe_secret_path", "secret storage path is unsafe", 500
    )


def _absolute_without_final_resolution(path: Union[str, Path]) -> Path:
    """Normalize dot segments without following the selected final component."""

    return Path(os.path.abspath(os.fspath(Path(path).expanduser())))


def _directory_open_flags() -> int:
    flags = os.O_RDONLY
    flags |= getattr(os, "O_CLOEXEC", 0)
    flags |= getattr(os, "O_DIRECTORY", 0)
    flags |= getattr(os, "O_NOFOLLOW", 0)
    return flags


def _file_open_flags(flags: int) -> int:
    return flags | getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_NOFOLLOW", 0)


def _same_object(left: os.stat_result, right: os.stat_result) -> bool:
    return (left.st_dev, left.st_ino) == (right.st_dev, right.st_ino)


def _open_state_root(path: Path) -> Tuple[int, bool]:
    created = False
    try:
        details = path.lstat()
    except FileNotFoundError:
        try:
            path.mkdir(parents=True, mode=0o700)
            created = True
        except FileExistsError:
            pass
        except OSError:
            _unsafe_secret_path()
        try:
            details = path.lstat()
        except OSError:
            _unsafe_secret_path()
    if stat.S_ISLNK(details.st_mode) or not stat.S_ISDIR(details.st_mode):
        _unsafe_secret_path()
    try:
        descriptor = os.open(str(path), _directory_open_flags())
        opened = os.fstat(descriptor)
    except OSError:
        _unsafe_secret_path()
    if not stat.S_ISDIR(opened.st_mode) or not _same_object(details, opened):
        os.close(descriptor)
        _unsafe_secret_path()
    if created:
        os.fchmod(descriptor, 0o700)
    return descriptor, created


def _open_secret_directory(root_descriptor: int) -> int:
    try:
        details = os.stat(
            "secrets", dir_fd=root_descriptor, follow_symlinks=False
        )
    except FileNotFoundError:
        try:
            os.mkdir("secrets", mode=0o700, dir_fd=root_descriptor)
        except FileExistsError:
            pass
        except OSError:
            _unsafe_secret_path()
        try:
            details = os.stat(
                "secrets", dir_fd=root_descriptor, follow_symlinks=False
            )
        except OSError:
            _unsafe_secret_path()
    except OSError:
        _unsafe_secret_path()
    if stat.S_ISLNK(details.st_mode) or not stat.S_ISDIR(details.st_mode):
        _unsafe_secret_path()
    try:
        descriptor = os.open(
            "secrets", _directory_open_flags(), dir_fd=root_descriptor
        )
        opened = os.fstat(descriptor)
    except OSError:
        _unsafe_secret_path()
    if not stat.S_ISDIR(opened.st_mode) or not _same_object(details, opened):
        os.close(descriptor)
        _unsafe_secret_path()
    os.fchmod(descriptor, 0o700)
    return descriptor


def _check_secret_descriptor(descriptor: int) -> os.stat_result:
    details = os.fstat(descriptor)
    if (
        not stat.S_ISREG(details.st_mode)
        or details.st_nlink != 1
        or details.st_mode & 0o077
        or (hasattr(os, "geteuid") and details.st_uid != os.geteuid())
    ):
        _unsafe_secret_path()
    return details


def _read_descriptor(descriptor: int) -> bytes:
    chunks = []
    while True:
        chunk = os.read(descriptor, 65536)
        if not chunk:
            return b"".join(chunks)
        chunks.append(chunk)


def _write_descriptor(descriptor: int, value: bytes) -> None:
    view = memoryview(value)
    while view:
        written = os.write(descriptor, view)
        if written < 1:
            _unsafe_secret_path()
        view = view[written:]


def _secret_directory_still_pinned(
    root_descriptor: int, secret_descriptor: int
) -> None:
    try:
        current = os.stat(
            "secrets", dir_fd=root_descriptor, follow_symlinks=False
        )
        opened = os.fstat(secret_descriptor)
    except OSError:
        _unsafe_secret_path()
    if (
        stat.S_ISLNK(current.st_mode)
        or not stat.S_ISDIR(current.st_mode)
        or not _same_object(current, opened)
    ):
        _unsafe_secret_path()


def load_or_create_secret(
    path: Union[str, Path], *, size: int = 32, encode: bool = True
) -> Union[str, bytes]:
    """Atomically create or load an owner-only random secret.

    ``O_EXCL`` makes concurrent first start deterministic: exactly one process
    creates the authority, and every other process reads that same file.
    """

    destination = _absolute_without_final_resolution(path)
    if (
        destination.parent.name != "secrets"
        or not destination.name
        or destination.name in {".", ".."}
    ):
        _unsafe_secret_path()
    state_root = destination.parent.parent
    raw = secrets.token_bytes(size)
    encoded = _b64url(raw).encode("ascii") if encode else raw
    root_descriptor = -1
    secret_descriptor = -1
    created_descriptor: Optional[int] = None
    read_descriptor: Optional[int] = None
    try:
        root_descriptor, _created_root = _open_state_root(state_root)
        secret_descriptor = _open_secret_directory(root_descriptor)
        try:
            created_descriptor = os.open(
                destination.name,
                _file_open_flags(os.O_WRONLY | os.O_CREAT | os.O_EXCL),
                0o600,
                dir_fd=secret_descriptor,
            )
        except FileExistsError:
            created_descriptor = None
        except OSError:
            _unsafe_secret_path()
        if created_descriptor is not None:
            _check_secret_descriptor(created_descriptor)
            _write_descriptor(
                created_descriptor, encoded + (b"\n" if encode else b"")
            )
            os.fsync(created_descriptor)
            os.fchmod(created_descriptor, 0o600)
            os.close(created_descriptor)
            created_descriptor = None
        try:
            read_descriptor = os.open(
                destination.name,
                _file_open_flags(os.O_RDONLY),
                dir_fd=secret_descriptor,
            )
        except OSError:
            _unsafe_secret_path()
        opened_file = _check_secret_descriptor(read_descriptor)
        contents = _read_descriptor(read_descriptor)
        try:
            current_file = os.stat(
                destination.name,
                dir_fd=secret_descriptor,
                follow_symlinks=False,
            )
        except OSError:
            _unsafe_secret_path()
        if stat.S_ISLNK(current_file.st_mode) or not _same_object(
            current_file, opened_file
        ):
            _unsafe_secret_path()
        _secret_directory_still_pinned(root_descriptor, secret_descriptor)
    finally:
        if read_descriptor is not None:
            os.close(read_descriptor)
        if created_descriptor is not None:
            os.close(created_descriptor)
        if secret_descriptor >= 0:
            os.close(secret_descriptor)
        if root_descriptor >= 0:
            os.close(root_descriptor)
    if encode:
        try:
            value = contents.strip().decode("ascii")
            if len(_b64url_decode(value)) < size:
                _unsafe_secret_path()
        except (UnicodeError, ValueError):
            _unsafe_secret_path()
        return value
    if len(contents) < size:
        _unsafe_secret_path()
    return contents


def load_or_create_bearer_token(state_root: Union[str, Path]) -> str:
    path = (
        _absolute_without_final_resolution(state_root)
        / "secrets"
        / "api-token"
    )
    result = load_or_create_secret(path, size=32, encode=True)
    return str(result)


def require_literal_loopback(host: str) -> str:
    """Return a normalized literal loopback address or deny it.

    Hostnames such as ``localhost`` are intentionally rejected; name resolution
    is outside this local trust boundary.
    """

    candidate = host[1:-1] if host.startswith("[") and host.endswith("]") else host
    try:
        address = ipaddress.ip_address(candidate)
    except ValueError as exc:
        raise AuthorizationError(
            "non_loopback_host", "the service requires a literal loopback address", 400
        ) from exc
    if not address.is_loopback:
        raise AuthorizationError(
            "non_loopback_host", "the service may bind only to loopback", 400
        )
    return address.compressed


def authority(host: str = DEFAULT_HOST, port: int = DEFAULT_PORT) -> str:
    normalized = require_literal_loopback(host)
    rendered = "[%s]" % normalized if ":" in normalized else normalized
    if not isinstance(port, int) or isinstance(port, bool) or not (1 <= port <= 65535):
        raise ValueError("port must be between 1 and 65535")
    return "%s:%d" % (rendered, port)


def expected_origin(host: str = DEFAULT_HOST, port: int = DEFAULT_PORT) -> str:
    return "http://" + authority(host, port)


def validate_request_origin(
    host_header: Optional[str],
    origin_header: Optional[str],
    *,
    host: str = DEFAULT_HOST,
    port: int = DEFAULT_PORT,
    require_origin: bool = False,
) -> None:
    expected_authority = authority(host, port)
    if not host_header or not hmac.compare_digest(host_header.strip(), expected_authority):
        raise AuthorizationError("invalid_host", "Host is not the app origin", 403)
    if not origin_header:
        if require_origin:
            raise AuthorizationError("origin_required", "Origin is required", 403)
        return
    parsed = urlsplit(origin_header)
    if (
        parsed.scheme != "http"
        or parsed.username is not None
        or parsed.password is not None
        or parsed.path not in {"", "/"}
        or parsed.query
        or parsed.fragment
        or parsed.netloc != expected_authority
    ):
        raise AuthorizationError("invalid_origin", "Origin is not the app origin", 403)


def reject_credentials_in_target(target: str) -> None:
    """Reject credentials in the request target before routing or logging."""

    parsed = urlsplit(target)
    for name, _value in parse_qsl(parsed.query, keep_blank_values=True):
        if name.casefold() in SENSITIVE_QUERY_NAMES:
            raise AuthorizationError(
                "credential_in_url", "credentials are not accepted in URLs", 400
            )


def bearer_from_header(header: Optional[str]) -> str:
    if not header:
        raise AuthorizationError("bearer_required", "Bearer authority is required")
    scheme, separator, value = header.partition(" ")
    if separator != " " or scheme.casefold() != "bearer" or not value.strip():
        raise AuthorizationError("invalid_bearer", "Bearer authority is malformed")
    if any(character.isspace() for character in value.strip()):
        raise AuthorizationError("invalid_bearer", "Bearer authority is malformed")
    return value.strip()


class AuthManager:
    """Own local bearer authority and short-lived browser sessions."""

    def __init__(
        self,
        state_root: Union[str, Path],
        *,
        host: str = DEFAULT_HOST,
        port: int = DEFAULT_PORT,
        session_ttl_seconds: int = 900,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self.state_root = _absolute_without_final_resolution(state_root)
        self.host = require_literal_loopback(host)
        self.port = port
        authority(self.host, self.port)
        if not (30 <= session_ttl_seconds <= 3600):
            raise ValueError("session_ttl_seconds must be between 30 and 3600")
        self.session_ttl_seconds = session_ttl_seconds
        self.session_renewal_window_seconds = min(
            60, max(5, session_ttl_seconds // 10)
        )
        self.clock = clock
        self._api_token = load_or_create_bearer_token(self.state_root)
        session_key_path = self.state_root / "secrets" / "session-key"
        self._session_key = bytes(
            load_or_create_secret(session_key_path, size=32, encode=False)
        )
        self._revoked_sessions = set()  # type: ignore[var-annotated]
        self._lock = threading.RLock()

    @property
    def api_token(self) -> str:
        """Return authority to a trusted local launcher/CLI only."""

        return self._api_token

    def authorize_bearer(
        self,
        authorization_header: Optional[str],
        *,
        host_header: Optional[str],
        origin_header: Optional[str] = None,
    ) -> AuthContext:
        validate_request_origin(
            host_header,
            origin_header,
            host=self.host,
            port=self.port,
            require_origin=False,
        )
        supplied = bearer_from_header(authorization_header)
        if not hmac.compare_digest(supplied, self._api_token):
            raise AuthorizationError("invalid_bearer", "Bearer authority is invalid")
        return AuthContext("bearer", "local-api-client", "local:full")

    def establish_local_ui_session(
        self,
        *,
        cookie_header: Optional[str],
        host_header: Optional[str],
        origin_header: Optional[str],
        fetch_site_header: Optional[str],
        intent_header: Optional[str],
    ) -> SessionBundle:
        """Create or resume the bounded first-party loopback browser session.

        This handshake is the Hapa same-machine UI bootstrap.  It carries no
        bearer or bootstrap secret.  A cross-origin page cannot provide the
        custom intent header without a preflight, and this service denies
        preflights.  Exact Host/Origin and browser fetch metadata remain
        defense in depth for the trusted local-OS-account boundary.
        """

        validate_request_origin(
            host_header,
            origin_header,
            host=self.host,
            port=self.port,
            require_origin=True,
        )
        if fetch_site_header != "same-origin" or not isinstance(intent_header, str):
            raise AuthorizationError(
                "bootstrap_unavailable",
                "Automatic local session bootstrap is available only to the first-party loopback UI",
                403,
            )
        if not hmac.compare_digest(intent_header, LOCAL_UI_BOOTSTRAP_INTENT):
            raise AuthorizationError(
                "bootstrap_unavailable",
                "Automatic local session bootstrap is available only to the first-party loopback UI",
                403,
            )
        if cookie_header:
            try:
                token = self._session_from_cookie(cookie_header)
                claims = self._decode_session(token)
            except AuthorizationError:
                pass
            else:
                remaining = int(claims["exp"]) - int(self.clock())
                if remaining > self.session_renewal_window_seconds:
                    return SessionBundle(
                        "",
                        str(claims["csrf"]),
                        int(claims["exp"]),
                        str(claims["sid"]),
                        resumed=True,
                    )
        return self._create_session()

    def _create_session(self) -> SessionBundle:
        now = int(self.clock())
        expires = now + self.session_ttl_seconds
        session_id = _b64url(secrets.token_bytes(18))
        csrf = _b64url(secrets.token_bytes(24))
        claims = {
            "aud": "hapa-language-browser",
            "csrf": csrf,
            "exp": expires,
            "iat": now,
            "scope": "browser:local",
            "sid": session_id,
        }
        encoded = _b64url(
            json.dumps(
                claims,
                ensure_ascii=False,
                allow_nan=False,
                separators=(",", ":"),
                sort_keys=True,
            ).encode("utf-8")
        )
        signature = _b64url(
            hmac.new(self._session_key, encoded.encode("ascii"), hashlib.sha256).digest()
        )
        token = encoded + "." + signature
        cookie = (
            "%s=%s; Path=/; HttpOnly; SameSite=Strict; Max-Age=%d"
            % (SESSION_COOKIE, token, self.session_ttl_seconds)
        )
        return SessionBundle(cookie, csrf, expires, session_id)

    def _decode_session(self, token: str) -> Mapping[str, Any]:
        encoded, separator, supplied_signature = token.partition(".")
        if separator != "." or not encoded or not supplied_signature:
            raise AuthorizationError("invalid_session", "Session is malformed")
        expected_signature = _b64url(
            hmac.new(self._session_key, encoded.encode("ascii"), hashlib.sha256).digest()
        )
        if not hmac.compare_digest(supplied_signature, expected_signature):
            raise AuthorizationError("invalid_session", "Session is invalid")
        try:
            claims = json.loads(_b64url_decode(encoded).decode("utf-8"))
        except (ValueError, UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise AuthorizationError("invalid_session", "Session is malformed") from exc
        required = {"aud", "csrf", "exp", "iat", "scope", "sid"}
        if not isinstance(claims, dict) or not required.issubset(claims):
            raise AuthorizationError("invalid_session", "Session is malformed")
        if claims.get("aud") != "hapa-language-browser":
            raise AuthorizationError("invalid_session", "Session audience is invalid")
        now = int(self.clock())
        if not isinstance(claims.get("exp"), int) or claims["exp"] <= now:
            raise AuthorizationError("session_expired", "Session has expired")
        with self._lock:
            revoked = claims.get("sid") in self._revoked_sessions
        if revoked:
            raise AuthorizationError("session_revoked", "Session has been revoked")
        return claims

    @staticmethod
    def _session_from_cookie(cookie_header: Optional[str]) -> str:
        if not cookie_header:
            raise AuthorizationError("session_required", "Browser session is required")
        cookie = SimpleCookie()
        try:
            cookie.load(cookie_header)
        except Exception as exc:
            raise AuthorizationError("invalid_session", "Session cookie is malformed") from exc
        morsel = cookie.get(SESSION_COOKIE)
        if morsel is None or not morsel.value:
            raise AuthorizationError("session_required", "Browser session is required")
        return morsel.value

    def authorize_browser(
        self,
        cookie_header: Optional[str],
        *,
        method: str,
        host_header: Optional[str],
        origin_header: Optional[str],
        csrf_header: Optional[str] = None,
    ) -> AuthContext:
        unsafe = method.upper() in UNSAFE_METHODS
        validate_request_origin(
            host_header,
            origin_header,
            host=self.host,
            port=self.port,
            require_origin=unsafe,
        )
        token = self._session_from_cookie(cookie_header)
        claims = self._decode_session(token)
        if unsafe:
            expected_csrf = claims.get("csrf")
            if (
                not isinstance(csrf_header, str)
                or not isinstance(expected_csrf, str)
                or not hmac.compare_digest(csrf_header, expected_csrf)
            ):
                raise AuthorizationError("csrf_required", "CSRF authority is invalid", 403)
        return AuthContext(
            "browser_session",
            "local-browser",
            str(claims["scope"]),
            session_id=str(claims["sid"]),
        )

    def revoke_session(self, cookie_header: Optional[str]) -> None:
        token = self._session_from_cookie(cookie_header)
        claims = self._decode_session(token)
        with self._lock:
            self._revoked_sessions.add(str(claims["sid"]))
