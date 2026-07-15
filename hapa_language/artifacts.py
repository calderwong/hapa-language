"""Private, content-addressed artifact custody for Hapa Language.

Artifact bytes are addressed by SHA-256 and live outside the databases.  A
metadata sidecar records the policy facts required to decide whether a caller
may retain or redistribute the bytes.  Raw and derived objects use separate
namespaces even when their bytes happen to be identical.
"""

import copy
import hashlib
import json
import os
import re
import stat
import tempfile
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Union

from .events import PUBLIC_PRIVACY_CLASSES, canonical_json, utc_now


ARTIFACT_SCHEMA_VERSION = "hapa.language.artifact.v1"
ARTIFACT_CLASSES = frozenset({"raw", "derived"})
AVAILABILITY_STATES = frozenset(
    {"available", "missing", "unavailable", "withdrawn", "quarantined"}
)
PRIVATE_EXPORT_CLASSES = frozenset({"never", "private_backup"})
DIGEST_RE = re.compile(r"^[0-9a-f]{64}$")


class ArtifactError(RuntimeError):
    """Raised when artifact custody or policy validation fails."""


class ArtifactUnavailableError(ArtifactError):
    """Raised when requested bytes are truthfully unavailable."""


def _digest_bytes(value: bytes) -> str:
    return hashlib.sha256(value).hexdigest()


def _record_digest(record: Mapping[str, Any]) -> str:
    covered = {key: value for key, value in record.items() if key != "record_digest"}
    return _digest_bytes(canonical_json(covered).encode("utf-8"))


def _validate_digest(digest: str) -> str:
    if not isinstance(digest, str) or DIGEST_RE.fullmatch(digest) is None:
        raise ArtifactError("artifact digest must be 64 lowercase hexadecimal characters")
    return digest


def _validate_class(artifact_class: str) -> str:
    if artifact_class not in ARTIFACT_CLASSES:
        raise ArtifactError("artifact_class must be raw or derived")
    return artifact_class


def _private_directory(path: Path) -> None:
    path.mkdir(parents=True, exist_ok=True, mode=0o700)
    details = path.lstat()
    if stat.S_ISLNK(details.st_mode) or not stat.S_ISDIR(details.st_mode):
        raise ArtifactError("managed artifact path must be a real directory")
    os.chmod(str(path), 0o700)


def _read_regular(path: Path) -> bytes:
    flags = os.O_RDONLY
    if hasattr(os, "O_NOFOLLOW"):
        flags |= os.O_NOFOLLOW
    try:
        descriptor = os.open(str(path), flags)
    except (FileNotFoundError, OSError) as exc:
        raise ArtifactUnavailableError("artifact resource is missing") from exc
    try:
        details = os.fstat(descriptor)
        if not stat.S_ISREG(details.st_mode):
            raise ArtifactError("managed artifact path is not a regular file")
        chunks: List[bytes] = []
        while True:
            chunk = os.read(descriptor, 1024 * 1024)
            if not chunk:
                break
            chunks.append(chunk)
        return b"".join(chunks)
    finally:
        os.close(descriptor)


def _atomic_write(path: Path, value: bytes, mode: int = 0o600) -> None:
    _private_directory(path.parent)
    descriptor, temporary = tempfile.mkstemp(prefix=".incoming-", dir=str(path.parent))
    try:
        os.fchmod(descriptor, mode)
        view = memoryview(value)
        while view:
            written = os.write(descriptor, view)
            view = view[written:]
        os.fsync(descriptor)
        os.close(descriptor)
        descriptor = -1
        os.replace(temporary, str(path))
        directory = os.open(str(path.parent), os.O_RDONLY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)
    finally:
        if descriptor >= 0:
            os.close(descriptor)
        try:
            os.unlink(temporary)
        except FileNotFoundError:
            pass


def _mapping(value: Any, field: str) -> Dict[str, Any]:
    if not isinstance(value, Mapping) or not value:
        raise ArtifactError("%s metadata must be a non-empty object" % field)
    return copy.deepcopy(dict(value))


def _first_string(value: Mapping[str, Any], names: List[str]) -> Optional[str]:
    for name in names:
        candidate = value.get(name)
        if isinstance(candidate, str) and candidate.strip():
            return candidate.strip()
    return None


class ArtifactStore:
    """A SHA-256 artifact store rooted below mutable runtime state."""

    def __init__(self, state_root: Union[str, Path]) -> None:
        self.state_root = Path(state_root).expanduser().resolve()
        _private_directory(self.state_root)
        self.root = self.state_root / "artifacts"
        if self.root.exists() and self.root.is_symlink():
            raise ArtifactError("artifact root cannot be a symbolic link")
        _private_directory(self.root)
        for artifact_class in sorted(ARTIFACT_CLASSES):
            class_root = self.root / artifact_class
            _private_directory(class_root)
            _private_directory(class_root / "sha256")
            _private_directory(class_root / "metadata")

    def content_path(self, digest: str, artifact_class: str = "raw") -> Path:
        digest = _validate_digest(digest)
        artifact_class = _validate_class(artifact_class)
        return self.root / artifact_class / "sha256" / digest[:2] / digest

    def metadata_path(self, digest: str, artifact_class: str = "raw") -> Path:
        digest = _validate_digest(digest)
        artifact_class = _validate_class(artifact_class)
        return self.root / artifact_class / "metadata" / digest[:2] / (digest + ".json")

    @staticmethod
    def artifact_id(digest: str, artifact_class: str = "raw") -> str:
        return "urn:hapa:language:artifact:%s:sha256:%s" % (
            _validate_class(artifact_class),
            _validate_digest(digest),
        )

    @staticmethod
    def _normalize_policy(
        *,
        source: Any,
        license_info: Any,
        consent: Any,
        retention: Any,
        derivation: Any,
        artifact_class: str,
        privacy_class: str,
        export_class: str,
    ) -> Dict[str, Any]:
        source_value = _mapping(source, "source")
        source_id = _first_string(source_value, ["identifier", "source_id", "id", "uri"])
        if source_id is None:
            raise ArtifactError("source metadata requires an identifier")
        source_value["identifier"] = source_id

        license_value = _mapping(license_info, "license")
        license_id = _first_string(
            license_value, ["identifier", "license_id", "id", "spdx"]
        )
        if license_id is None:
            raise ArtifactError("license metadata requires an identifier")
        license_value["identifier"] = license_id

        consent_value = _mapping(consent, "consent")
        required = consent_value.get("required", True)
        if not isinstance(required, bool):
            raise ArtifactError("consent.required must be boolean")
        granted = consent_value.get("granted", consent_value.get("allowed"))
        if granted is None and consent_value.get("status") in {"granted", "not_required"}:
            granted = True
        if granted is None and not required:
            granted = False
        if not isinstance(granted, bool):
            raise ArtifactError("consent metadata requires a boolean granted/allowed fact")
        consent_value["required"] = required
        consent_value["granted"] = granted

        retention_value = _mapping(retention, "retention")
        if _first_string(retention_value, ["policy"]) is None:
            raise ArtifactError("retention metadata requires a policy")

        if derivation is None and artifact_class == "raw":
            derivation_value = {"type": "original", "parent_artifact_ids": []}
        else:
            derivation_value = _mapping(derivation, "derivation")
        parents = derivation_value.get(
            "parent_artifact_ids", derivation_value.get("parents", [])
        )
        if not isinstance(parents, list) or not all(
            isinstance(parent, str) and parent for parent in parents
        ):
            raise ArtifactError("derivation parents must be an array of artifact IDs")
        if artifact_class == "raw" and parents:
            raise ArtifactError("raw artifacts cannot name derived parents")
        if artifact_class == "derived" and not parents:
            raise ArtifactError("derived artifacts require at least one parent artifact")
        derivation_value["parent_artifact_ids"] = list(parents)

        if not isinstance(privacy_class, str) or not privacy_class:
            raise ArtifactError("privacy_class must be non-empty")
        if not isinstance(export_class, str) or not export_class:
            raise ArtifactError("export_class must be non-empty")
        is_public = privacy_class in PUBLIC_PRIVACY_CLASSES or privacy_class.startswith("public_")
        if not is_public and export_class not in PRIVATE_EXPORT_CLASSES:
            raise ArtifactError("private artifact cannot use a public export class")
        if is_public:
            redistributable = license_value.get(
                "redistributable", license_value.get("allows_redistribution")
            )
            if redistributable is not True:
                raise ArtifactError("public artifact requires explicit redistribution rights")
            if required and not granted:
                raise ArtifactError("public artifact requires active scoped consent")

        return {
            "source": source_value,
            "license": license_value,
            "consent": consent_value,
            "retention": retention_value,
            "derivation": derivation_value,
        }

    def _build_record(
        self,
        digest: str,
        byte_length: Optional[int],
        *,
        artifact_class: str,
        media_type: str,
        privacy_class: str,
        export_class: str,
        source: Any,
        license_info: Any,
        consent: Any,
        retention: Any,
        derivation: Any,
        availability_state: str,
        availability_reason: Optional[str],
        extensions: Optional[Mapping[str, Any]],
    ) -> Dict[str, Any]:
        policy = self._normalize_policy(
            source=source,
            license_info=license_info,
            consent=consent,
            retention=retention,
            derivation=derivation,
            artifact_class=artifact_class,
            privacy_class=privacy_class,
            export_class=export_class,
        )
        if not isinstance(media_type, str) or not media_type.strip():
            raise ArtifactError("media_type must be non-empty")
        record: Dict[str, Any] = {
            "schema_version": ARTIFACT_SCHEMA_VERSION,
            "artifact_id": self.artifact_id(digest, artifact_class),
            "artifact_class": artifact_class,
            "digest_algorithm": "sha256",
            "digest": digest,
            "byte_length": byte_length,
            "media_type": media_type.strip(),
            "privacy_class": privacy_class,
            "export_class": export_class,
            "source": policy["source"],
            "license": policy["license"],
            "consent": policy["consent"],
            "retention": policy["retention"],
            "derivation": policy["derivation"],
            "availability": {
                "state": availability_state,
                "reason": availability_reason,
                "checked_at": utc_now(),
            },
            "extensions": copy.deepcopy(dict(extensions or {})),
        }
        record["record_digest"] = _record_digest(record)
        return record

    def _write_record(self, record: Mapping[str, Any]) -> Dict[str, Any]:
        path = self.metadata_path(str(record["digest"]), str(record["artifact_class"]))
        existing = self.metadata(str(record["digest"]), str(record["artifact_class"]))
        if existing is not None:
            old = copy.deepcopy(existing)
            new = copy.deepcopy(dict(record))
            for value in (old, new):
                value.pop("record_digest", None)
                value.pop("availability", None)
            if old != new:
                raise ArtifactError("artifact metadata conflicts with an existing digest")
        _atomic_write(path, (canonical_json(record) + "\n").encode("utf-8"))
        return copy.deepcopy(dict(record))

    def put_bytes(
        self,
        content: bytes,
        metadata: Optional[Mapping[str, Any]] = None,
        *,
        artifact_class: str = "raw",
        kind: Optional[str] = None,
        media_type: str = "application/octet-stream",
        privacy_class: str = "private_media",
        export_class: str = "never",
        source: Any = None,
        license: Any = None,
        consent: Any = None,
        retention: Any = None,
        derivation: Any = None,
        extensions: Optional[Mapping[str, Any]] = None,
    ) -> Dict[str, Any]:
        if not isinstance(content, (bytes, bytearray, memoryview)):
            raise ArtifactError("artifact content must be bytes")
        values = dict(metadata or {})
        artifact_class = kind or str(values.get("artifact_class", artifact_class))
        artifact_class = _validate_class(artifact_class)
        media_type = str(values.get("media_type", media_type))
        privacy_class = str(values.get("privacy_class", privacy_class))
        export_class = str(values.get("export_class", export_class))
        source = source if source is not None else values.get("source")
        license = license if license is not None else values.get("license")
        consent = consent if consent is not None else values.get("consent")
        retention = retention if retention is not None else values.get("retention")
        derivation = derivation if derivation is not None else values.get("derivation")
        extensions = extensions if extensions is not None else values.get("extensions")
        raw = bytes(content)
        digest = _digest_bytes(raw)
        record = self._build_record(
            digest,
            len(raw),
            artifact_class=artifact_class,
            media_type=media_type,
            privacy_class=privacy_class,
            export_class=export_class,
            source=source,
            license_info=license,
            consent=consent,
            retention=retention,
            derivation=derivation,
            availability_state="available",
            availability_reason=None,
            extensions=extensions,
        )
        path = self.content_path(digest, artifact_class)
        if path.exists():
            if path.is_symlink() or _digest_bytes(_read_regular(path)) != digest:
                raise ArtifactError("existing artifact bytes fail their content address")
        else:
            _atomic_write(path, raw)
        return self._write_record(record)

    def put_file(self, source_path: Union[str, Path], **metadata: Any) -> Dict[str, Any]:
        path = Path(source_path).expanduser()
        if path.is_symlink() or not path.is_file():
            raise ArtifactError("artifact source must be a regular, non-symlink file")
        return self.put_bytes(_read_regular(path), **metadata)

    def put(self, content: Any, **metadata: Any) -> Dict[str, Any]:
        if isinstance(content, (str, Path)):
            return self.put_file(content, **metadata)
        if hasattr(content, "read"):
            value = content.read()
            return self.put_bytes(value, **metadata)
        return self.put_bytes(content, **metadata)

    def register_missing(
        self,
        digest: str,
        metadata: Optional[Mapping[str, Any]] = None,
        *,
        reason: str = "resource_not_present",
        expected_byte_length: Optional[int] = None,
        **fields: Any
    ) -> Dict[str, Any]:
        digest = _validate_digest(digest)
        values = dict(metadata or {})
        values.update(fields)
        artifact_class = _validate_class(str(values.pop("artifact_class", values.pop("kind", "raw"))))
        record = self._build_record(
            digest,
            expected_byte_length,
            artifact_class=artifact_class,
            media_type=str(values.pop("media_type", "application/octet-stream")),
            privacy_class=str(values.pop("privacy_class", "private_media")),
            export_class=str(values.pop("export_class", "never")),
            source=values.pop("source", None),
            license_info=values.pop("license", None),
            consent=values.pop("consent", None),
            retention=values.pop("retention", None),
            derivation=values.pop("derivation", None),
            availability_state="missing",
            availability_reason=reason,
            extensions=values.pop("extensions", None),
        )
        if self.content_path(digest, artifact_class).exists():
            raise ArtifactError("cannot register present artifact bytes as missing")
        return self._write_record(record)

    def metadata(self, digest: str, artifact_class: str = "raw") -> Optional[Dict[str, Any]]:
        path = self.metadata_path(digest, artifact_class)
        if not path.exists():
            return None
        if path.is_symlink():
            raise ArtifactError("artifact metadata cannot be a symbolic link")
        try:
            value = json.loads(_read_regular(path).decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ArtifactError("artifact metadata is invalid JSON") from exc
        if not isinstance(value, dict):
            raise ArtifactError("artifact metadata must be an object")
        return value

    def describe(self, digest: str, artifact_class: str = "raw") -> Dict[str, Any]:
        digest = _validate_digest(digest)
        artifact_class = _validate_class(artifact_class)
        result = self.verify(digest, artifact_class)
        metadata = result.get("metadata")
        if metadata is not None:
            metadata = copy.deepcopy(metadata)
            metadata["availability"] = result["availability"]
            return metadata
        return {
            "artifact_id": self.artifact_id(digest, artifact_class),
            "artifact_class": artifact_class,
            "digest_algorithm": "sha256",
            "digest": digest,
            "availability": result["availability"],
        }

    resolve = describe

    def verify(self, digest: str, artifact_class: str = "raw") -> Dict[str, Any]:
        digest = _validate_digest(digest)
        artifact_class = _validate_class(artifact_class)
        errors: List[str] = []
        metadata = self.metadata(digest, artifact_class)
        if metadata is None:
            errors.append("metadata_missing")
        else:
            if metadata.get("digest") != digest or metadata.get("artifact_class") != artifact_class:
                errors.append("metadata_identity_mismatch")
            if metadata.get("record_digest") != _record_digest(metadata):
                errors.append("metadata_digest_mismatch")
        path = self.content_path(digest, artifact_class)
        exists = path.exists()
        if exists and path.is_symlink():
            errors.append("content_path_symlink")
            exists = False
        if exists:
            raw = _read_regular(path)
            if _digest_bytes(raw) != digest:
                errors.append("content_digest_mismatch")
            if metadata is not None and metadata.get("byte_length") != len(raw):
                errors.append("content_length_mismatch")
        else:
            errors.append("content_missing")
        recorded_state = (
            metadata.get("availability", {}).get("state")
            if isinstance(metadata, Mapping)
            and isinstance(metadata.get("availability"), Mapping)
            else None
        )
        if "content_digest_mismatch" in errors or "metadata_digest_mismatch" in errors:
            state, reason = "quarantined", "integrity_verification_failed"
        elif not exists:
            state = "missing"
            reason = "resource_not_present"
        elif recorded_state in {"withdrawn", "unavailable", "quarantined"}:
            state = str(recorded_state)
            reason = metadata.get("availability", {}).get("reason")
        else:
            state, reason = "available", None
        return {
            "ok": not errors and state == "available",
            "artifact_id": self.artifact_id(digest, artifact_class),
            "digest": digest,
            "artifact_class": artifact_class,
            "availability": {"state": state, "reason": reason},
            "errors": errors,
            "metadata": metadata,
        }

    def read_bytes(self, digest: str, artifact_class: str = "raw") -> bytes:
        result = self.verify(digest, artifact_class)
        if not result["ok"]:
            state = result["availability"]["state"]
            if state in {"missing", "unavailable", "withdrawn"}:
                raise ArtifactUnavailableError("artifact is %s" % state)
            raise ArtifactError("artifact integrity verification failed: " + ";".join(result["errors"]))
        return _read_regular(self.content_path(digest, artifact_class))

    get_bytes = read_bytes

    def list_metadata(self, artifact_class: Optional[str] = None) -> List[Dict[str, Any]]:
        classes = [_validate_class(artifact_class)] if artifact_class else sorted(ARTIFACT_CLASSES)
        records: List[Dict[str, Any]] = []
        for selected in classes:
            root = self.root / selected / "metadata"
            for path in sorted(root.glob("[0-9a-f][0-9a-f]/*.json")):
                digest = path.stem
                record = self.metadata(digest, selected)
                if record is not None:
                    records.append(record)
        return records


ArtifactRepository = ArtifactStore
