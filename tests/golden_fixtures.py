"""Golden C01 fixture audit and cross-surface execution helpers."""

from __future__ import annotations

import copy
import hashlib
import http.client
import io
import json
import re
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple
from urllib.parse import quote

from hapa_language.api import create_server
from hapa_language.cli import main as cli_main
from hapa_language.events import canonical_json
from hapa_language.service import HapaLanguageService


ROOT = Path(__file__).resolve().parents[1]
FIXTURE_ROOT = ROOT / "tests" / "fixtures" / "golden"

_HEX_64 = re.compile(r"^[0-9a-f]{64}$")
_RFC3339_UTC = re.compile(
    r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d{3,6})?Z$"
)
_SAFE_SCHEMA = re.compile(r"^hapa\.language\.[a-z0-9._-]+\.v\d+$")
_SECRET_VALUE_PATTERNS = (
    re.compile(r"HAPA_PRIVATE_CANARY_", re.IGNORECASE),
    re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----"),
    re.compile(r"\bBearer\s+[A-Za-z0-9._-]{8,}", re.IGNORECASE),
    re.compile(r"\b(?:csrf|token|password|secret)\s*[:=]\s*[A-Za-z0-9._-]{8,}", re.IGNORECASE),
)
_PROHIBITED_KEYS = frozenset(
    {
        "access_token",
        "api_token",
        "authorization",
        "bearer_token",
        "biometric_template",
        "bootstrap_secret",
        "camera_recording",
        "csrf",
        "csrf_token",
        "hesitation_pattern",
        "learner_email",
        "mastery_evidence",
        "microphone_recording",
        "password",
        "private_evidence",
        "private_key",
        "private_note",
        "raw_attempt",
        "raw_audio",
        "raw_response",
        "raw_transcript",
        "raw_video",
        "recording_bytes",
        "secret",
        "session_cookie",
        "session_token",
        "transcript",
        "video_recording",
        "voiceprint",
    }
)
_MEDIA_BYTE_KEYS = frozenset(
    {"audio_bytes", "base64", "binary", "blob", "data_uri", "media_bytes", "video_bytes"}
)
_NORMALIZATION_CONTRACT = {
    "rules": [
        {
            "kind": "receipt_digest",
            "path": "$[*].result.receipt.digest",
            "replacement": "<dynamic-private-ledger-receipt-digest>",
            "value_rule": "lowercase SHA-256",
        },
        {
            "kind": "timestamp",
            "path": "$[*].result.lesson.started_at",
            "replacement": "<dynamic-rfc3339-timestamp>",
            "value_rule": "RFC3339 UTC date-time ending in Z",
        },
        {
            "kind": "timestamp",
            "path": "$[*].result.lesson.last_step_at",
            "replacement": "<dynamic-rfc3339-timestamp>",
            "value_rule": "RFC3339 UTC date-time ending in Z",
        },
        {
            "kind": "timestamp",
            "path": "$[*].result.lesson.stage_trace[*].observed_at",
            "replacement": "<dynamic-rfc3339-timestamp>",
            "value_rule": "RFC3339 UTC date-time ending in Z",
        },
        {
            "kind": "timestamp",
            "path": "$[*].result.lesson.completed_at",
            "replacement": "<dynamic-rfc3339-timestamp>",
            "value_rule": "RFC3339 UTC date-time ending in Z",
        },
        {
            "kind": "timestamp",
            "path": "$[*].result.lesson.review_due_at",
            "replacement": "<dynamic-rfc3339-timestamp>",
            "value_rule": "RFC3339 UTC date-time ending in Z",
        },
        {
            "kind": "timestamp",
            "path": "$[*].result.lesson.delayed_review.due_at",
            "replacement": "<dynamic-rfc3339-timestamp>",
            "value_rule": "RFC3339 UTC date-time ending in Z",
        },
        {
            "kind": "timestamp",
            "path": "$[*].result.practice.observed_at",
            "replacement": "<dynamic-rfc3339-timestamp>",
            "value_rule": "RFC3339 UTC date-time ending in Z",
        },
        {
            "kind": "timestamp",
            "path": "$[*].result.practice.recorded_at",
            "replacement": "<dynamic-rfc3339-timestamp>",
            "value_rule": "RFC3339 UTC date-time ending in Z",
        },
    ],
    "scope": "exact trace paths only; event IDs, object IDs, versions, and state remain exact",
}
_SYNTHETIC_LEARNER_ID = "learner:fixture-only-c01-golden"
_SYNTHETIC_LESSON_ID = "lesson:fixture-only-c01-golden"


class GoldenFixtureError(AssertionError):
    """A deterministic fixture or cross-surface contract diverged."""


def _reject_duplicate_members(pairs: Sequence[Tuple[str, Any]]) -> Dict[str, Any]:
    result: Dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise GoldenFixtureError("duplicate JSON member: %s" % key)
        result[key] = value
    return result


def load_json(path: Path) -> Dict[str, Any]:
    try:
        value = json.loads(
            path.read_text(encoding="utf-8"),
            object_pairs_hook=_reject_duplicate_members,
            parse_constant=lambda value: (_ for _ in ()).throw(
                GoldenFixtureError("non-finite JSON number: %s" % value)
            ),
        )
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise GoldenFixtureError("fixture JSON is unreadable: %s" % path.name) from exc
    if not isinstance(value, dict):
        raise GoldenFixtureError("fixture root must be a JSON object: %s" % path.name)
    return value


def fixture_bytes(value: Mapping[str, Any]) -> bytes:
    """Return the committed deterministic UTF-8 JSON encoding."""

    return (canonical_json(value) + "\n").encode("utf-8")


def sha256_bytes(value: bytes) -> str:
    return hashlib.sha256(value).hexdigest()


def canonical_digest(value: Any) -> str:
    return sha256_bytes(canonical_json(value).encode("utf-8"))


def _safe_fixture_path(relative: Any) -> str:
    if not isinstance(relative, str) or not relative or Path(relative).name != relative:
        raise GoldenFixtureError("manifest path must be one fixture filename")
    if not relative.endswith(".json") or relative == "manifest.json":
        raise GoldenFixtureError("manifest may declare JSON payload files only")
    return relative


def audit_value(
    value: Any,
    *,
    path: str = "$",
    synthetic_learner_id: str = _SYNTHETIC_LEARNER_ID,
) -> None:
    """Deny secrets, raw learner fields, real identities, and media bytes."""

    if isinstance(value, Mapping):
        for raw_key, child in value.items():
            if not isinstance(raw_key, str):
                raise GoldenFixtureError("non-string object key at %s" % path)
            key = re.sub(r"([a-z0-9])([A-Z])", r"\1_\2", raw_key)
            key = re.sub(r"[-\s]+", "_", key).casefold()
            child_path = "%s.%s" % (path, raw_key)
            if key in _PROHIBITED_KEYS:
                raise GoldenFixtureError(
                    "prohibited_private_or_secret_field:%s" % child_path
                )
            if key in _MEDIA_BYTE_KEYS:
                raise GoldenFixtureError("media_bytes_forbidden:%s" % child_path)
            if key == "learner_id" and child != synthetic_learner_id:
                raise GoldenFixtureError("only the synthetic learner sentinel is allowed")
            if key == "lesson_id" and child not in {None, _SYNTHETIC_LESSON_ID}:
                raise GoldenFixtureError("only the synthetic lesson sentinel is allowed")
            audit_value(
                child,
                path=child_path,
                synthetic_learner_id=synthetic_learner_id,
            )
        return
    if isinstance(value, list):
        for index, child in enumerate(value):
            audit_value(
                child,
                path="%s[%d]" % (path, index),
                synthetic_learner_id=synthetic_learner_id,
            )
        return
    if isinstance(value, str):
        if any(pattern.search(value) for pattern in _SECRET_VALUE_PATTERNS):
            raise GoldenFixtureError("secret_like_value:%s" % path)
        learner_ids = re.findall(r"\blearner:[A-Za-z0-9._:-]+", value)
        if any(identifier != synthetic_learner_id for identifier in learner_ids):
            raise GoldenFixtureError("non-synthetic learner identifier at %s" % path)


def verify_payload_digest(entry: Mapping[str, Any], encoded: bytes) -> None:
    expected = entry.get("sha256")
    if not isinstance(expected, str) or _HEX_64.fullmatch(expected) is None:
        raise GoldenFixtureError("manifest payload digest is invalid")
    if sha256_bytes(encoded) != expected:
        raise GoldenFixtureError("fixture_digest_mismatch")


def verify_canonical_encoding(value: Mapping[str, Any], encoded: bytes) -> None:
    if encoded != fixture_bytes(value):
        raise GoldenFixtureError("noncanonical_fixture_encoding")


def audit_fixture_set(
    manifest_override: Optional[Mapping[str, Any]] = None,
) -> Dict[str, Any]:
    """Verify manifest completeness, exact bytes, metadata, privacy, and rights."""

    manifest_path = FIXTURE_ROOT / "manifest.json"
    if manifest_path.is_symlink():
        raise GoldenFixtureError("golden manifest may not be a symlink")
    manifest = (
        load_json(manifest_path)
        if manifest_override is None
        else copy.deepcopy(dict(manifest_override))
    )
    if manifest_override is None:
        verify_canonical_encoding(manifest, manifest_path.read_bytes())
    if set(manifest) != {
        "canonicalization",
        "fixture_set_id",
        "manifest_metadata",
        "payload_files",
        "schema_version",
    }:
        raise GoldenFixtureError("golden manifest has an unsupported shape")
    if manifest.get("schema_version") != "hapa.language.golden-fixture-manifest.v1":
        raise GoldenFixtureError("golden manifest schema is unsupported")
    if manifest.get("canonicalization") != "hapa.language.canonical-json.v1+utf8+lf":
        raise GoldenFixtureError("golden manifest canonicalization is unsupported")
    metadata = manifest.get("manifest_metadata")
    if not isinstance(metadata, Mapping) or set(metadata) != {
        "license",
        "privacy",
        "provenance",
        "purpose",
        "truth_status",
    }:
        raise GoldenFixtureError("manifest metadata is incomplete")
    entries = manifest.get("payload_files")
    if not isinstance(entries, list) or not entries:
        raise GoldenFixtureError("golden manifest has no payload files")

    declared: Dict[str, Mapping[str, Any]] = {}
    payloads: Dict[str, Dict[str, Any]] = {}
    for entry in entries:
        if not isinstance(entry, Mapping) or set(entry) != {
            "license",
            "path",
            "privacy",
            "provenance",
            "purpose",
            "schema",
            "sha256",
            "truth_status",
        }:
            raise GoldenFixtureError("manifest payload metadata is incomplete")
        relative = _safe_fixture_path(entry.get("path"))
        if relative in declared:
            raise GoldenFixtureError("manifest repeats a payload file")
        if not isinstance(entry.get("schema"), str) or _SAFE_SCHEMA.fullmatch(
            str(entry["schema"])
        ) is None:
            raise GoldenFixtureError("manifest payload schema is invalid")
        for field in ("purpose", "truth_status"):
            if not isinstance(entry.get(field), str) or not entry[field]:
                raise GoldenFixtureError("manifest payload %s is missing" % field)
        if not isinstance(entry.get("provenance"), Mapping) or not entry["provenance"]:
            raise GoldenFixtureError("manifest payload provenance is missing")
        license_value = entry.get("license")
        if (
            not isinstance(license_value, Mapping)
            or not isinstance(license_value.get("id"), str)
            or not license_value["id"]
            or not isinstance(license_value.get("scope"), str)
            or not license_value["scope"]
        ):
            raise GoldenFixtureError("manifest_payload_license_missing")
        privacy = entry.get("privacy")
        if not isinstance(privacy, Mapping) or privacy != {
            "class": "synthetic_test_fixture",
            "contains_media_bytes": False,
            "contains_personal_data": False,
            "contains_raw_learner_data": False,
        }:
            raise GoldenFixtureError("manifest payload privacy statement is unsafe")
        path = FIXTURE_ROOT / relative
        if path.is_symlink():
            raise GoldenFixtureError("golden payload may not be a symlink")
        encoded = path.read_bytes()
        verify_payload_digest(entry, encoded)
        payload = load_json(path)
        if payload.get("schema_version") != entry["schema"]:
            raise GoldenFixtureError("manifest schema does not match payload")
        verify_canonical_encoding(payload, encoded)
        audit_value(payload)
        declared[relative] = entry
        payloads[relative] = payload

    all_paths = list(FIXTURE_ROOT.rglob("*"))
    if any(path.is_symlink() for path in all_paths):
        raise GoldenFixtureError("golden fixture tree may not contain symlinks")
    actual = {
        str(path.relative_to(FIXTURE_ROOT))
        for path in all_paths
        if path.is_file() and path != manifest_path
    }
    if actual != set(declared):
        raise GoldenFixtureError("fixture directory and manifest diverge")
    audit_value(manifest)
    return {"manifest": manifest, "payloads": payloads}


def normalization_contract(story: Mapping[str, Any]) -> Dict[str, Any]:
    supplied = story.get("normalization")
    if supplied != _NORMALIZATION_CONTRACT:
        raise GoldenFixtureError("story normalization contract changed")
    return copy.deepcopy(_NORMALIZATION_CONTRACT)


def normalize_dynamic(value: Any, contract: Mapping[str, Any]) -> Any:
    """Normalize only the exact asserted trace paths in the fixture contract."""

    if contract != _NORMALIZATION_CONTRACT:
        raise GoldenFixtureError("unsupported dynamic normalization contract")

    def parse_path(rendered: Any) -> Tuple[Any, ...]:
        if not isinstance(rendered, str) or not rendered.startswith("$"):
            raise GoldenFixtureError("normalization path is invalid")
        position = 1
        tokens: List[Any] = []
        while position < len(rendered):
            if rendered.startswith("[*]", position):
                tokens.append("*")
                position += 3
                continue
            if rendered[position] == ".":
                match = re.match(r"\.([A-Za-z_][A-Za-z0-9_]*)", rendered[position:])
                if match is None:
                    raise GoldenFixtureError("normalization path is invalid")
                tokens.append(match.group(1))
                position += len(match.group(0))
                continue
            raise GoldenFixtureError("normalization path is invalid")
        return tuple(tokens)

    compiled = []
    for rule in contract["rules"]:
        if not isinstance(rule, Mapping) or set(rule) != {
            "kind",
            "path",
            "replacement",
            "value_rule",
        }:
            raise GoldenFixtureError("normalization rule is invalid")
        tokens = parse_path(rule["path"])
        if rule["kind"] not in {"receipt_digest", "timestamp"}:
            raise GoldenFixtureError("normalization kind is invalid")
        compiled.append((tokens, rule))
    match_counts = [0 for _item in compiled]

    def path_matches(pattern: Tuple[Any, ...], actual: Tuple[Any, ...]) -> bool:
        return len(pattern) == len(actual) and all(
            expected == "*" or expected == supplied
            for expected, supplied in zip(pattern, actual)
        )

    def visit(current: Any, path: Tuple[Any, ...]) -> Any:
        matches = [
            index
            for index, (pattern, _rule) in enumerate(compiled)
            if path_matches(pattern, path)
        ]
        if len(matches) > 1:
            raise GoldenFixtureError("normalization rules overlap")
        if matches:
            index = matches[0]
            rule = compiled[index][1]
            if rule["kind"] == "timestamp":
                valid = isinstance(current, str) and _RFC3339_UTC.fullmatch(current)
            else:
                valid = isinstance(current, str) and _HEX_64.fullmatch(current)
            if not valid:
                raise GoldenFixtureError("dynamic field violates its asserted value rule")
            match_counts[index] += 1
            return rule["replacement"]
        if isinstance(current, Mapping):
            return {
                key: visit(current[key], path + (key,)) for key in sorted(current)
            }
        if isinstance(current, list):
            return [visit(child, path + (index,)) for index, child in enumerate(current)]
        return copy.deepcopy(current)

    normalized = visit(value, ())
    if any(count == 0 for count in match_counts):
        raise GoldenFixtureError("a documented normalization path matched no trace value")

    def reject_uncovered_timestamp(current: Any, path: str) -> None:
        if isinstance(current, Mapping):
            for key, child in current.items():
                reject_uncovered_timestamp(child, "%s.%s" % (path, key))
        elif isinstance(current, list):
            for index, child in enumerate(current):
                reject_uncovered_timestamp(child, "%s[%d]" % (path, index))
        elif isinstance(current, str) and _RFC3339_UTC.fullmatch(current):
            raise GoldenFixtureError("uncovered dynamic timestamp at %s" % path)

    reject_uncovered_timestamp(normalized, "$")
    return normalized


def assert_surface_equality(
    traces: Mapping[str, Sequence[Mapping[str, Any]]],
    contract: Mapping[str, Any],
) -> List[Dict[str, Any]]:
    normalized = {
        name: normalize_dynamic(list(trace), contract) for name, trace in traces.items()
    }
    names = sorted(normalized)
    if not names:
        raise GoldenFixtureError("no surface traces were supplied")
    oracle = normalized[names[0]]
    oracle_bytes = canonical_json(oracle)
    for name in names[1:]:
        if canonical_json(normalized[name]) != oracle_bytes:
            raise GoldenFixtureError("surface_divergence:%s" % name)
    return copy.deepcopy(oracle)


@dataclass
class SurfaceRun:
    trace: List[Dict[str, Any]]
    evidence: Dict[str, Any]


class _CoreAdapter:
    def __init__(self, state_root: Path) -> None:
        self.service = HapaLanguageService(data_root=ROOT / "data", state_root=state_root)

    def card(self, identifier: str) -> Dict[str, Any]:
        return self.service.card(identifier)

    def graph(self, identifier: str) -> Dict[str, Any]:
        return self.service.graph(identifier)

    def lesson_start(self, command: Mapping[str, Any], key: str) -> Dict[str, Any]:
        return self.service.lesson_start(command, key)

    def lesson_step(self, command: Mapping[str, Any], key: str) -> Dict[str, Any]:
        return self.service.lesson_step(command, key)

    def lesson_complete(self, command: Mapping[str, Any], key: str) -> Dict[str, Any]:
        return self.service.lesson_complete(command, key)

    def practice(self, command: Mapping[str, Any], key: str) -> Dict[str, Any]:
        return self.service.practice(command, key)

    def lesson(self, identifier: str) -> Dict[str, Any]:
        return self.service.lesson(identifier)

    def progress(self, learner_id: str) -> Dict[str, Any]:
        return self.service.progress(learner_id)

    def reviews(self, learner_id: str) -> Dict[str, Any]:
        return self.service.reviews(learner_id)

    def close(self) -> Dict[str, Any]:
        return {"shared_core": True}


class _CliAdapter:
    def __init__(self, state_root: Path) -> None:
        self.state_root = state_root
        self.line_counts: List[int] = []

    def _invoke(self, *arguments: str) -> Dict[str, Any]:
        stdout = io.StringIO()
        stderr = io.StringIO()
        code = cli_main(
            [
                "--state-root",
                str(self.state_root),
                "--data-root",
                str(ROOT / "data"),
                *arguments,
            ],
            stdin=io.StringIO(),
            stdout=stdout,
            stderr=stderr,
        )
        rendered = stdout.getvalue() or stderr.getvalue()
        if code != 0 or not rendered:
            raise GoldenFixtureError("JSON CLI story operation failed")
        self.line_counts.append(rendered.count("\n"))
        try:
            value = json.loads(rendered)
        except json.JSONDecodeError as exc:
            raise GoldenFixtureError("JSON CLI emitted invalid JSON") from exc
        if not isinstance(value, dict):
            raise GoldenFixtureError("JSON CLI result was not an object")
        return value

    @staticmethod
    def _json(value: Mapping[str, Any]) -> str:
        return canonical_json(value)

    def card(self, identifier: str) -> Dict[str, Any]:
        return self._invoke("card", identifier)

    def graph(self, identifier: str) -> Dict[str, Any]:
        return self._invoke("graph", identifier)

    def lesson_start(self, command: Mapping[str, Any], key: str) -> Dict[str, Any]:
        return self._invoke(
            "lesson", "start", "--json", self._json(command), "--idempotency-key", key
        )

    def lesson_step(self, command: Mapping[str, Any], key: str) -> Dict[str, Any]:
        return self._invoke(
            "lesson", "step", "--json", self._json(command), "--idempotency-key", key
        )

    def lesson_complete(self, command: Mapping[str, Any], key: str) -> Dict[str, Any]:
        return self._invoke(
            "lesson", "complete", "--json", self._json(command), "--idempotency-key", key
        )

    def practice(self, command: Mapping[str, Any], key: str) -> Dict[str, Any]:
        return self._invoke(
            "practice", "--json", self._json(command), "--idempotency-key", key
        )

    def lesson(self, identifier: str) -> Dict[str, Any]:
        return self._invoke("lesson", "show", "--lesson-id", identifier)

    def progress(self, learner_id: str) -> Dict[str, Any]:
        return self._invoke("progress", "--learner-id", learner_id)

    def reviews(self, learner_id: str) -> Dict[str, Any]:
        return self._invoke("reviews", "--learner-id", learner_id)

    def close(self) -> Dict[str, Any]:
        return {
            "json_cli": True,
            "one_json_line_per_operation": bool(self.line_counts)
            and set(self.line_counts) == {1},
        }


class _ApiAdapter:
    def __init__(self, state_root: Path) -> None:
        self.server = create_server(
            port=0, data_root=ROOT / "data", state_root=state_root
        )
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.host = "127.0.0.1:%d" % self.server.bind_port
        unauthorized, _payload = self._request(
            "GET", "/v1/cards/C01", bearer=False, expected=None
        )
        self.unauthorized_status = unauthorized

    def _request(
        self,
        method: str,
        path: str,
        body: Optional[Mapping[str, Any]] = None,
        key: Optional[str] = None,
        *,
        bearer: bool = True,
        expected: Optional[int] = 200,
    ) -> Tuple[int, Dict[str, Any]]:
        connection = http.client.HTTPConnection(
            "127.0.0.1", self.server.bind_port, timeout=5
        )
        headers = {"Accept": "application/json", "Host": self.host}
        if bearer:
            headers["Authorization"] = "Bearer " + self.server.api_token
        encoded = None
        if body is not None:
            encoded = canonical_json(body).encode("utf-8")
            headers["Content-Type"] = "application/json"
        if key is not None:
            headers["Idempotency-Key"] = key
        connection.request(method, path, body=encoded, headers=headers)
        response = connection.getresponse()
        status = response.status
        try:
            payload = json.loads(response.read())
        finally:
            connection.close()
        if expected is not None and status != expected:
            raise GoldenFixtureError("protected API story operation failed")
        if not isinstance(payload, dict):
            raise GoldenFixtureError("protected API result was not an object")
        return status, payload

    def card(self, identifier: str) -> Dict[str, Any]:
        return self._request("GET", "/v1/cards/" + quote(identifier, safe=""))[1]

    def graph(self, identifier: str) -> Dict[str, Any]:
        return self._request("GET", "/v1/graph/" + quote(identifier, safe=""))[1]

    def lesson_start(self, command: Mapping[str, Any], key: str) -> Dict[str, Any]:
        return self._request("POST", "/v1/lessons/start", command, key)[1]

    def lesson_step(self, command: Mapping[str, Any], key: str) -> Dict[str, Any]:
        return self._request("POST", "/v1/lessons/step", command, key)[1]

    def lesson_complete(self, command: Mapping[str, Any], key: str) -> Dict[str, Any]:
        return self._request("POST", "/v1/lessons/complete", command, key)[1]

    def practice(self, command: Mapping[str, Any], key: str) -> Dict[str, Any]:
        return self._request("POST", "/v1/practice", command, key)[1]

    def lesson(self, identifier: str) -> Dict[str, Any]:
        return self._request("GET", "/v1/lessons/" + quote(identifier, safe=""))[1]

    def progress(self, learner_id: str) -> Dict[str, Any]:
        if learner_id != "learner:local":
            raise GoldenFixtureError("API golden story uses the isolated local learner sentinel")
        return self._request("GET", "/v1/progress")[1]

    def reviews(self, learner_id: str) -> Dict[str, Any]:
        if learner_id != "learner:local":
            raise GoldenFixtureError("API golden story uses the isolated local learner sentinel")
        return self._request("GET", "/v1/reviews")[1]

    def close(self) -> Dict[str, Any]:
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=2)
        return {
            "protected_api": True,
            "unauthorized_card_status": self.unauthorized_status,
        }


def _story_trace(adapter: Any, story: Mapping[str, Any]) -> List[Dict[str, Any]]:
    commands = story.get("commands")
    if not isinstance(commands, Mapping):
        raise GoldenFixtureError("golden story commands are missing")
    candidate = story.get("candidate")
    if not isinstance(candidate, Mapping):
        raise GoldenFixtureError("golden story candidate is missing")
    code = str(candidate.get("code"))
    trace: List[Dict[str, Any]] = []

    def record(operation: str, result: Mapping[str, Any]) -> Dict[str, Any]:
        value = copy.deepcopy(dict(result))
        trace.append({"operation": operation, "result": value})
        return value

    record("card.read", adapter.card(code))
    record("graph.read", adapter.graph(code))
    start = commands.get("lesson_start")
    if not isinstance(start, Mapping):
        raise GoldenFixtureError("lesson start fixture is missing")
    started = record(
        "lesson.start",
        adapter.lesson_start(start["command"], str(start["idempotency_key"])),
    )
    lesson = started["lesson"]
    for item in commands.get("lesson_steps", []):
        if not isinstance(item, Mapping):
            raise GoldenFixtureError("lesson step fixture is invalid")
        command = item["command"]
        if command.get("expected_version") != lesson.get("version"):
            raise GoldenFixtureError("fixture lesson version does not follow the prior receipt")
        stepped = record(
            "lesson.step.%s" % command["step"],
            adapter.lesson_step(command, str(item["idempotency_key"])),
        )
        lesson = stepped["lesson"]
    completion = commands.get("lesson_complete")
    if not isinstance(completion, Mapping):
        raise GoldenFixtureError("lesson completion fixture is missing")
    if completion["command"].get("expected_version") != lesson.get("version"):
        raise GoldenFixtureError("fixture completion version does not follow the prior receipt")
    completed = record(
        "lesson.complete",
        adapter.lesson_complete(
            completion["command"], str(completion["idempotency_key"])
        ),
    )
    lesson = completed["lesson"]
    practice = commands.get("practice_record")
    if not isinstance(practice, Mapping):
        raise GoldenFixtureError("practice fixture is missing")
    if practice["command"].get("expected_lesson_version") != lesson.get("version"):
        raise GoldenFixtureError("fixture practice version does not follow completion")
    record(
        "practice.record",
        adapter.practice(practice["command"], str(practice["idempotency_key"])),
    )
    lesson_id = str(start["command"]["lesson_id"])
    record("lesson.show", adapter.lesson(lesson_id))
    return trace


def run_core_story(story: Mapping[str, Any], state_root: Path) -> SurfaceRun:
    adapter = _CoreAdapter(state_root)
    trace = _story_trace(adapter, story)
    return SurfaceRun(trace=trace, evidence=adapter.close())


def run_cli_story(story: Mapping[str, Any], state_root: Path) -> SurfaceRun:
    adapter = _CliAdapter(state_root)
    trace = _story_trace(adapter, story)
    return SurfaceRun(trace=trace, evidence=adapter.close())


def run_api_story(story: Mapping[str, Any], state_root: Path) -> SurfaceRun:
    adapter = _ApiAdapter(state_root)
    try:
        trace = _story_trace(adapter, story)
    finally:
        evidence = adapter.close()
    return SurfaceRun(trace=trace, evidence=evidence)


def browser_payload(trace: Sequence[Mapping[str, Any]]) -> Dict[str, Any]:
    by_operation = {
        item.get("operation"): item.get("result")
        for item in trace
        if isinstance(item, Mapping)
    }
    detail = by_operation.get("card.read")
    graph = by_operation.get("graph.read")
    if not isinstance(detail, Mapping) or not isinstance(graph, Mapping):
        raise GoldenFixtureError("browser Card inputs are missing")
    if detail.get("graph") != graph.get("graph") or detail.get("claims") != graph.get(
        "claims"
    ):
        raise GoldenFixtureError("browser Card and graph payloads diverge")
    return {
        "canonical_detail": copy.deepcopy(dict(detail)),
        "selected_bundle": {
            "card": copy.deepcopy(detail["card"]),
            "claims": copy.deepcopy(graph["claims"]),
            "claimsResolved": True,
            "graph": copy.deepcopy(graph["graph"]),
            "graphResolved": True,
            "loading": False,
            "partial": False,
            "sources": copy.deepcopy(detail["sources"]),
            "sourcesResolved": True,
        },
    }


def audit_browser_contract(story: Mapping[str, Any]) -> Dict[str, Any]:
    app = (ROOT / "web" / "app.js").read_text(encoding="utf-8")
    contract = story.get("browser_contract")
    if not isinstance(contract, Mapping):
        raise GoldenFixtureError("browser contract is missing")
    required_fragments = contract.get("required_static_fragments")
    if not isinstance(required_fragments, list) or not required_fragments:
        raise GoldenFixtureError("browser static fragments are missing")
    missing = [fragment for fragment in required_fragments if fragment not in app]
    if missing:
        raise GoldenFixtureError("browser no longer consumes the golden payload contract")
    return {
        "browser_consumes_protected_card_detail": True,
        "browser_consumes_protected_graph": True,
        "offline_state_visible": True,
        "text_only_degraded_state_visible": True,
    }


def json_pointer_set(value: Any, pointer: str, replacement: Any) -> Any:
    if not isinstance(pointer, str) or not pointer.startswith("/"):
        raise GoldenFixtureError("tamper JSON pointer is invalid")
    result = copy.deepcopy(value)
    current = result
    parts = [part.replace("~1", "/").replace("~0", "~") for part in pointer[1:].split("/")]
    for part in parts[:-1]:
        if isinstance(current, list):
            current = current[int(part)]
        elif isinstance(current, dict):
            current = current.setdefault(part, {})
        else:
            raise GoldenFixtureError("tamper JSON pointer cannot be applied")
    final = parts[-1]
    if isinstance(current, list):
        current[int(final)] = replacement
    elif isinstance(current, dict):
        current[final] = replacement
    else:
        raise GoldenFixtureError("tamper JSON pointer cannot be applied")
    return result


__all__ = [
    "FIXTURE_ROOT",
    "GoldenFixtureError",
    "assert_surface_equality",
    "audit_browser_contract",
    "audit_fixture_set",
    "audit_value",
    "browser_payload",
    "canonical_digest",
    "fixture_bytes",
    "json_pointer_set",
    "load_json",
    "normalization_contract",
    "normalize_dynamic",
    "run_api_story",
    "run_cli_story",
    "run_core_story",
    "sha256_bytes",
    "verify_payload_digest",
    "verify_canonical_encoding",
]
