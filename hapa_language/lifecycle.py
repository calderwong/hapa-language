"""Owner-local background server lifecycle for the macOS launcher.

The runtime receipt contains no authority.  Status, automatic browser-session
readiness, and stop are confirmed against the authenticated loopback API and an
instance nonce, so a stale PID file cannot silently target an unrelated process.
"""

from __future__ import annotations

import argparse
import fcntl
import hashlib
import hmac
import http.client
import json
import os
import selectors
import secrets
import signal
import stat
import subprocess
import sys
import threading
import time
import uuid
import webbrowser
from pathlib import Path
from typing import Any, Dict, Mapping, Optional, Union

from .auth import load_or_create_bearer_token, require_literal_loopback
from .constants import DEFAULT_HOST, DEFAULT_PORT, state_root as default_state_root


RUNTIME_SCHEMA = "hapa.language.server-runtime.v1"
MAX_RECEIPT_BYTES = 16 * 1024
_STARTED_PROCESSES: Dict[int, subprocess.Popen] = {}


def _root(value: Optional[Union[str, Path]]) -> Path:
    selected = (
        default_state_root()
        if value is None
        else Path(os.path.abspath(os.fspath(Path(value).expanduser())))
    )
    try:
        details = selected.lstat()
    except FileNotFoundError:
        return selected
    if stat.S_ISLNK(details.st_mode) or not stat.S_ISDIR(details.st_mode):
        raise RuntimeError("state root is unsafe")
    return selected


def _runtime_directory(root: Path) -> Path:
    directory = root / "runtime"
    try:
        details = directory.lstat()
    except FileNotFoundError:
        directory.mkdir(parents=True, mode=0o700)
        details = directory.lstat()
    if stat.S_ISLNK(details.st_mode) or not stat.S_ISDIR(details.st_mode):
        raise RuntimeError("runtime directory is unsafe")
    os.chmod(str(directory), 0o700)
    return directory


def _receipt_path(root: Path) -> Path:
    return root / "runtime" / "server.json"


def _same_object(left: os.stat_result, right: os.stat_result) -> bool:
    return (left.st_dev, left.st_ino) == (right.st_dev, right.st_ino)


def _open_runtime_lock(root: Path, *, nonblocking: bool) -> int:
    directory = _runtime_directory(root)
    flags = os.O_RDWR | os.O_CREAT | getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_NOFOLLOW", 0)
    descriptor = os.open(str(directory / "server.lock"), flags, 0o600)
    details = os.fstat(descriptor)
    if (
        not stat.S_ISREG(details.st_mode)
        or details.st_nlink != 1
        or details.st_mode & 0o077
        or (hasattr(os, "geteuid") and details.st_uid != os.geteuid())
    ):
        os.close(descriptor)
        raise RuntimeError("runtime lock is unsafe")
    os.fchmod(descriptor, 0o600)
    operation = fcntl.LOCK_EX | (fcntl.LOCK_NB if nonblocking else 0)
    try:
        fcntl.flock(descriptor, operation)
    except Exception:
        os.close(descriptor)
        raise
    return descriptor


def _write_receipt(root: Path, receipt: Mapping[str, Any]) -> None:
    directory = _runtime_directory(root)
    destination = directory / "server.json"
    temporary = directory / (".server.%s.tmp" % uuid.uuid4().hex)
    encoded = (json.dumps(dict(receipt), sort_keys=True, separators=(",", ":")) + "\n").encode("utf-8")
    descriptor = os.open(str(temporary), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        os.write(descriptor, encoded)
        os.fsync(descriptor)
        os.fchmod(descriptor, 0o600)
    finally:
        os.close(descriptor)
    os.replace(str(temporary), str(destination))


def _read_receipt(root: Path) -> Optional[Dict[str, Any]]:
    path = _receipt_path(root)
    try:
        details = path.lstat()
    except FileNotFoundError:
        return None
    if (
        stat.S_ISLNK(details.st_mode)
        or not stat.S_ISREG(details.st_mode)
        or details.st_nlink != 1
        or details.st_size > MAX_RECEIPT_BYTES
        or details.st_mode & 0o077
        or (hasattr(os, "geteuid") and details.st_uid != os.geteuid())
    ):
        raise RuntimeError("runtime receipt is unsafe")
    flags = os.O_RDONLY | getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_NOFOLLOW", 0)
    descriptor = os.open(str(path), flags)
    try:
        opened = os.fstat(descriptor)
        if not _same_object(details, opened):
            raise RuntimeError("runtime receipt changed while opening")
        chunks = []
        total = 0
        while True:
            chunk = os.read(descriptor, min(4096, MAX_RECEIPT_BYTES + 1 - total))
            if not chunk:
                break
            chunks.append(chunk)
            total += len(chunk)
            if total > MAX_RECEIPT_BYTES:
                raise RuntimeError("runtime receipt is unsafe")
        current = path.lstat()
        if not _same_object(opened, current):
            raise RuntimeError("runtime receipt changed while reading")
    finally:
        os.close(descriptor)
    value = json.loads(b"".join(chunks).decode("utf-8"))
    required = {"schema_version", "instance_id", "pid", "host", "port", "started_at"}
    if (
        not isinstance(value, dict)
        or set(value) != required
        or value.get("schema_version") != RUNTIME_SCHEMA
        or not isinstance(value.get("instance_id"), str)
        or not isinstance(value.get("pid"), int)
        or isinstance(value.get("pid"), bool)
        or value["pid"] < 2
        or not isinstance(value.get("port"), int)
        or isinstance(value.get("port"), bool)
        or not (1 <= value["port"] <= 65535)
        or not isinstance(value.get("started_at"), str)
        or not isinstance(value.get("host"), str)
    ):
        raise RuntimeError("runtime receipt is invalid")
    require_literal_loopback(value.get("host"))
    return value


def _remove_receipt_if_matches(root: Path, expected: Mapping[str, Any]) -> bool:
    try:
        lock_descriptor = _open_runtime_lock(root, nonblocking=True)
    except BlockingIOError:
        return False
    try:
        current = _read_receipt(root)
        if current != dict(expected):
            return False
        _receipt_path(root).unlink()
        return True
    finally:
        os.close(lock_descriptor)


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True


class _InstanceUnverified(RuntimeError):
    pass


def _host_header(receipt: Mapping[str, Any]) -> str:
    return (
        "[%s]:%d" % (receipt["host"], receipt["port"])
        if ":" in receipt["host"]
        else "%s:%d" % (receipt["host"], receipt["port"])
    )


def _verified_request(
    root: Path,
    receipt: Mapping[str, Any],
    method: str,
    path: str,
    body: Optional[Mapping[str, Any]] = None,
) -> Dict[str, Any]:
    host_header = _host_header(receipt)
    challenge = secrets.token_hex(32)
    connection = http.client.HTTPConnection(receipt["host"], receipt["port"], timeout=2)
    try:
        connection.request(
            "GET",
            "/runtime/instance",
            headers={"Host": host_header, "X-Hapa-Challenge": challenge},
        )
        probe_response = connection.getresponse()
        probe = json.loads(probe_response.read().decode("utf-8"))
        expected = hmac.new(
            receipt["instance_id"].encode("utf-8"),
            challenge.encode("ascii"),
            hashlib.sha256,
        ).hexdigest()
        if (
            probe_response.status != 200
            or not isinstance(probe, dict)
            or not isinstance(probe.get("proof"), str)
            or not hmac.compare_digest(probe["proof"], expected)
            or connection.sock is None
        ):
            raise _InstanceUnverified("managed server instance is unverified")

        # Keep the authenticated request on the exact TCP connection that
        # answered the HMAC challenge.  A process that later rebinds the port
        # cannot receive authority from this already-established connection.
        token = load_or_create_bearer_token(root)
        encoded = None if body is None else json.dumps(dict(body), separators=(",", ":"))
        headers = {"Authorization": "Bearer " + token, "Host": host_header}
        if encoded is not None:
            headers["Content-Type"] = "application/json"
        connection.request(method, path, body=encoded, headers=headers)
        protected_response = connection.getresponse()
        payload = json.loads(protected_response.read().decode("utf-8"))
    finally:
        connection.close()
    if not isinstance(payload, dict) or protected_response.status >= 400:
        raise RuntimeError("managed server request failed")
    return payload


def status(state_root: Optional[Union[str, Path]] = None) -> Dict[str, Any]:
    root = _root(state_root)
    receipt = _read_receipt(root)
    if receipt is None:
        return {"ok": True, "status": "stopped", "managed": True}
    if not _alive(receipt["pid"]):
        return {
            "ok": False,
            "status": "stale_receipt",
            "managed": True,
            "repair_available": True,
        }
    try:
        live = _verified_request(root, receipt, "GET", "/v1/server/status")
    except _InstanceUnverified:
        return {
            "ok": False,
            "status": "instance_unverified",
            "managed": True,
            "pid": receipt["pid"],
            "host": receipt["host"],
            "port": receipt["port"],
        }
    except Exception:
        return {
            "ok": False,
            "status": "unreachable",
            "managed": True,
            "pid": receipt["pid"],
            "host": receipt["host"],
            "port": receipt["port"],
        }
    if live.get("instance_id") != receipt["instance_id"]:
        return {"ok": False, "status": "instance_mismatch", "managed": True}
    return live


def bootstrap(state_root: Optional[Union[str, Path]] = None) -> Dict[str, Any]:
    root = _root(state_root)
    receipt = _read_receipt(root)
    if receipt is None:
        return {"ok": False, "status": "stopped", "error": {"code": "server_not_running", "message": "managed server is not running", "status": 409}}
    if not _alive(receipt["pid"]):
        return {"ok": False, "status": "stale_receipt", "managed": True, "repair_available": True}
    try:
        result = _verified_request(root, receipt, "POST", "/v1/server/bootstrap", {})
    except _InstanceUnverified:
        return {"ok": False, "status": "instance_unverified", "managed": True}
    if result.get("instance_id") != receipt["instance_id"]:
        return {"ok": False, "status": "instance_mismatch", "managed": True}
    return result


def stop(state_root: Optional[Union[str, Path]] = None) -> Dict[str, Any]:
    root = _root(state_root)
    receipt = _read_receipt(root)
    if receipt is None:
        return {"ok": True, "status": "stopped", "managed": True, "already_stopped": True}
    if not _alive(receipt["pid"]):
        return {"ok": False, "status": "stale_receipt", "managed": True, "repair_available": True}
    try:
        result = _verified_request(
            root,
            receipt,
            "POST",
            "/v1/server/stop",
            {"instance_id": receipt["instance_id"]},
        )
    except _InstanceUnverified:
        return {"ok": False, "status": "instance_unverified", "managed": True}
    deadline = time.monotonic() + 8
    while time.monotonic() < deadline:
        if not _receipt_path(root).exists() or not _alive(receipt["pid"]):
            break
        time.sleep(0.05)
    if _receipt_path(root).exists() and _alive(receipt["pid"]):
        return {"ok": False, "status": "stop_timeout", "managed": True}
    process = _STARTED_PROCESSES.pop(receipt["pid"], None)
    if process is not None:
        try:
            process.wait(timeout=2)
        except subprocess.TimeoutExpired:
            pass
    return {"ok": True, "status": "stopped", "managed": True, "instance_id": result.get("instance_id")}


def repair(state_root: Optional[Union[str, Path]] = None) -> Dict[str, Any]:
    root = _root(state_root)
    receipt = _read_receipt(root)
    if receipt is None:
        return {"ok": True, "status": "healthy_stopped", "managed": True, "changed": False}
    if _alive(receipt["pid"]):
        inspected = status(root)
        if inspected.get("status") == "running":
            return {"ok": True, "status": "healthy_running", "managed": True, "changed": False}
        return inspected
    removed = _remove_receipt_if_matches(root, receipt)
    if not removed:
        return {
            "ok": False,
            "status": "repair_raced_live_worker",
            "managed": True,
            "changed": False,
        }
    return {
        "ok": True,
        "status": "stale_receipt_removed",
        "managed": True,
        "changed": True,
    }


def launch(
    *,
    state_root: Optional[Union[str, Path]] = None,
    data_root: Optional[Union[str, Path]] = None,
    host: str = DEFAULT_HOST,
    port: int = DEFAULT_PORT,
    open_browser: bool = False,
) -> Dict[str, Any]:
    root = _root(state_root)
    require_literal_loopback(host)
    current = status(root)
    if current.get("status") == "stale_receipt":
        repaired = repair(root)
        if repaired.get("ok") is not True:
            return repaired
        current = status(root)
    if current.get("status") == "running":
        result = bootstrap(root)
        result["reused_running_server"] = True
    elif current.get("ok") is False:
        return current
    else:
        command = [
            sys.executable,
            "-m",
            "hapa_language.lifecycle",
            "--worker",
            "--state-root",
            str(root),
            "--host",
            host,
            "--port",
            str(port),
        ]
        if data_root is not None:
            command.extend(["--data-root", str(Path(data_root).expanduser())])
        process = subprocess.Popen(
            command,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            start_new_session=True,
        )
        assert process.stdout is not None
        selector = selectors.DefaultSelector()
        selector.register(process.stdout, selectors.EVENT_READ)
        ready = selector.select(timeout=12)
        selector.close()
        if not ready:
            process.terminate()
            process.wait(timeout=2)
            return {"ok": False, "status": "start_timeout", "error": {"code": "server_start_timeout", "message": "managed server did not become ready", "status": 503}}
        line = process.stdout.readline()
        process.stdout.close()
        try:
            result = json.loads(line)
        except (ValueError, json.JSONDecodeError):
            process.terminate()
            process.wait(timeout=2)
            return {"ok": False, "status": "start_failed", "error": {"code": "server_start_failed", "message": "managed server did not return a valid startup receipt", "status": 503}}
        if result.get("ok") is True and isinstance(result.get("pid"), int):
            _STARTED_PROCESSES[result["pid"]] = process
        else:
            process.wait(timeout=2)
    if open_browser and result.get("ok") is True and isinstance(result.get("url"), str):
        result["browser_open_requested"] = bool(webbrowser.open(result["url"]))
    return result


def _remove_own_receipt(root: Path, instance_id: str) -> None:
    try:
        receipt = _read_receipt(root)
        if receipt is not None and receipt.get("instance_id") == instance_id:
            _receipt_path(root).unlink()
    except Exception:
        pass


def _worker(args: argparse.Namespace) -> int:
    from .api import create_server

    root = _root(args.state_root)
    try:
        lock_descriptor = _open_runtime_lock(root, nonblocking=True)
    except BlockingIOError:
        print(json.dumps({"ok": False, "status": "already_running"}), flush=True)
        return 1
    try:
        instance_id = "urn:hapa:language:server:" + str(uuid.uuid4())
        server = create_server(
            args.host,
            args.port,
            state_root=root,
            data_root=args.data_root,
            lifecycle_info={"instance_id": instance_id, "managed": True},
        )
        readiness = server.service.readiness()
        if readiness.get("ok") is not True:
            server.server_close()
            print(
                json.dumps(
                    {
                        "ok": False,
                        "status": "not_ready",
                        "error": {
                            "code": "server_not_ready",
                            "message": "managed server failed its readiness gate",
                            "status": 503,
                        },
                    },
                    sort_keys=True,
                    separators=(",", ":"),
                ),
                flush=True,
            )
            return 1
        receipt = {
            "schema_version": RUNTIME_SCHEMA,
            "instance_id": instance_id,
            "pid": os.getpid(),
            "host": server.bind_host,
            "port": server.bind_port,
            "started_at": server.lifecycle_status()["started_at"],
        }
        _write_receipt(root, receipt)

        def terminate(_signum: int, _frame: Any) -> None:
            threading.Thread(target=server.shutdown, daemon=True).start()

        signal.signal(signal.SIGTERM, terminate)
        signal.signal(signal.SIGINT, terminate)
        startup = server.lifecycle_status()
        startup.update(
            {
                "url": "http://%s:%d/" % (server.bind_host, server.bind_port),
                "browser_session_bootstrap": "automatic_same_origin",
                "manual_bootstrap_required": False,
                "readiness": readiness.get("status"),
            }
        )
        print(json.dumps(startup, sort_keys=True, separators=(",", ":")), flush=True)
        try:
            server.serve_forever()
        finally:
            server.server_close()
            _remove_own_receipt(root, instance_id)
        return 0
    finally:
        os.close(lock_descriptor)


def main(argv: Optional[list] = None) -> int:
    parser = argparse.ArgumentParser(add_help=False)
    parser.add_argument("--worker", action="store_true")
    parser.add_argument("--state-root")
    parser.add_argument("--data-root")
    parser.add_argument("--host", default=DEFAULT_HOST)
    parser.add_argument("--port", type=int, default=DEFAULT_PORT)
    args = parser.parse_args(argv)
    if not args.worker:
        return 2
    return _worker(args)


if __name__ == "__main__":
    raise SystemExit(main())
