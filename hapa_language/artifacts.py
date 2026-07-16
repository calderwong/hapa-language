"""Private, content-addressed artifact custody for Hapa Language.

Artifact bytes are addressed by SHA-256 and live outside the databases.  A
metadata sidecar records the policy facts required to decide whether a caller
may retain or redistribute the bytes.  Raw and derived objects use separate
namespaces even when their bytes happen to be identical.
"""

import copy
import fcntl
import hashlib
import io
import json
import os
import re
import stat
import uuid
from contextlib import contextmanager
from pathlib import Path
from typing import Any, BinaryIO, Dict, Iterator, List, Mapping, Optional, Tuple, Union

from .events import PUBLIC_PRIVACY_CLASSES, canonical_json, utc_now


ARTIFACT_SCHEMA_VERSION = "hapa.language.artifact.v1"
ARTIFACT_CLASSES = frozenset({"raw", "derived"})
AVAILABILITY_STATES = frozenset(
    {"available", "missing", "unavailable", "withdrawn", "quarantined"}
)
PRIVATE_EXPORT_CLASSES = frozenset({"never", "private_backup"})
DIGEST_RE = re.compile(r"^[0-9a-f]{64}$")
PREFIX_RE = re.compile(r"^[0-9a-f]{2}$")
DEFAULT_MAX_ARTIFACT_BYTES = 8 * 1024 * 1024 * 1024
DEFAULT_MAX_METADATA_BYTES = 2 * 1024 * 1024
DEFAULT_MAX_ARTIFACT_FILES = 1_000_000
STREAM_CHUNK_BYTES = 1024 * 1024

_DIRECTORY_FLAGS = os.O_RDONLY
if hasattr(os, "O_DIRECTORY"):
    _DIRECTORY_FLAGS |= os.O_DIRECTORY
if hasattr(os, "O_NOFOLLOW"):
    _DIRECTORY_FLAGS |= os.O_NOFOLLOW
if hasattr(os, "O_NONBLOCK"):
    _DIRECTORY_FLAGS |= os.O_NONBLOCK
if hasattr(os, "O_CLOEXEC"):
    _DIRECTORY_FLAGS |= os.O_CLOEXEC

_READ_FLAGS = os.O_RDONLY
if hasattr(os, "O_NOFOLLOW"):
    _READ_FLAGS |= os.O_NOFOLLOW
if hasattr(os, "O_NONBLOCK"):
    _READ_FLAGS |= os.O_NONBLOCK
if hasattr(os, "O_CLOEXEC"):
    _READ_FLAGS |= os.O_CLOEXEC


class ArtifactError(RuntimeError):
    """Raised when artifact custody or policy validation fails."""


class ArtifactUnavailableError(ArtifactError):
    """Raised when requested bytes are truthfully unavailable."""


class _PreadStream:
    """Descriptor reader with an independent logical offset."""

    def __init__(self, descriptor: int) -> None:
        self.descriptor = descriptor
        self.offset = 0

    def read(self, size: int) -> bytes:
        value = os.pread(self.descriptor, size, self.offset)
        self.offset += len(value)
        return value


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


def _positive_limit(value: int, field: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise ArtifactError("%s must be a positive integer" % field)
    return value


def _canonical_state_root(value: Union[str, Path]) -> Path:
    raw = os.path.abspath(os.fspath(Path(value).expanduser()))
    if raw == os.path.sep:
        raise ArtifactError("state root cannot be the filesystem root")
    try:
        details = os.lstat(raw)
    except FileNotFoundError:
        details = None
    if details is not None and stat.S_ISLNK(details.st_mode):
        raise ArtifactError("state root cannot be a symbolic link")
    parent = os.path.realpath(os.path.dirname(raw))
    return Path(parent) / os.path.basename(raw)


def _open_directory_tree(path: Path) -> int:
    """Create/open an absolute directory without following managed components."""

    if not path.is_absolute():
        raise ArtifactError("managed artifact root must be absolute")
    descriptor = os.open(os.path.sep, _DIRECTORY_FLAGS)
    try:
        components = path.parts[1:]
        for index, component in enumerate(components):
            child = -1
            if component in {"", ".", ".."} or os.path.sep in component:
                raise ArtifactError("managed artifact path component is invalid")
            try:
                child = os.open(component, _DIRECTORY_FLAGS, dir_fd=descriptor)
            except FileNotFoundError:
                try:
                    os.mkdir(component, 0o700, dir_fd=descriptor)
                    os.fsync(descriptor)
                except FileExistsError:
                    pass
                try:
                    child = os.open(component, _DIRECTORY_FLAGS, dir_fd=descriptor)
                except OSError as exc:
                    raise ArtifactError("managed artifact path must be a real directory") from exc
            except OSError as exc:
                raise ArtifactError("managed artifact path must be a real directory") from exc
            try:
                details = os.fstat(child)
                if not stat.S_ISDIR(details.st_mode):
                    raise ArtifactError("managed artifact path must be a real directory")
                if index == len(components) - 1:
                    os.fchmod(child, 0o700)
            except Exception:
                os.close(child)
                raise
            os.close(descriptor)
            descriptor = child
        return descriptor
    except Exception:
        os.close(descriptor)
        raise


def _open_directory_at(parent: int, name: str, *, create: bool) -> Optional[int]:
    if not isinstance(name, str) or not name or name in {".", ".."} or os.path.sep in name:
        raise ArtifactError("managed artifact path component is invalid")
    try:
        descriptor = os.open(name, _DIRECTORY_FLAGS, dir_fd=parent)
    except FileNotFoundError:
        if not create:
            return None
        try:
            os.mkdir(name, 0o700, dir_fd=parent)
            os.fsync(parent)
        except FileExistsError:
            pass
        try:
            descriptor = os.open(name, _DIRECTORY_FLAGS, dir_fd=parent)
        except OSError as exc:
            raise ArtifactError("managed artifact path must be a real directory") from exc
    except OSError as exc:
        raise ArtifactError("managed artifact path must be a real directory") from exc
    try:
        details = os.fstat(descriptor)
        if not stat.S_ISDIR(details.st_mode):
            raise ArtifactError("managed artifact path must be a real directory")
        os.fchmod(descriptor, 0o700)
    except Exception:
        os.close(descriptor)
        raise
    return descriptor


def _open_regular_at(parent: int, name: str) -> Optional[int]:
    try:
        descriptor = os.open(name, _READ_FLAGS, dir_fd=parent)
    except FileNotFoundError:
        return None
    except OSError as exc:
        raise ArtifactError("managed artifact file is unsafe or unavailable") from exc
    try:
        details = os.fstat(descriptor)
        if not stat.S_ISREG(details.st_mode):
            raise ArtifactError("managed artifact path is not a regular file")
        if details.st_nlink != 1:
            raise ArtifactError("managed artifact file must have exactly one link")
    except Exception:
        os.close(descriptor)
        raise
    return descriptor


def _write_all(descriptor: int, value: bytes) -> None:
    view = memoryview(value)
    while view:
        written = os.write(descriptor, view)
        if written <= 0:
            raise ArtifactError("artifact write made no progress")
        view = view[written:]


def _hash_descriptor(descriptor: int, limit: int) -> Tuple[str, int]:
    digest = hashlib.sha256()
    length = 0
    while True:
        chunk = os.read(descriptor, STREAM_CHUNK_BYTES)
        if not chunk:
            return digest.hexdigest(), length
        length += len(chunk)
        if length > limit:
            raise ArtifactError("artifact exceeds configured byte limit")
        digest.update(chunk)


def _read_descriptor(descriptor: int, limit: int) -> bytes:
    chunks: List[bytes] = []
    length = 0
    while True:
        chunk = os.read(descriptor, min(STREAM_CHUNK_BYTES, limit - length + 1))
        if not chunk:
            return b"".join(chunks)
        length += len(chunk)
        if length > limit:
            raise ArtifactError("artifact resource exceeds configured byte limit")
        chunks.append(chunk)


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

    def __init__(
        self,
        state_root: Union[str, Path],
        *,
        max_artifact_bytes: int = DEFAULT_MAX_ARTIFACT_BYTES,
        max_metadata_bytes: int = DEFAULT_MAX_METADATA_BYTES,
        max_artifact_files: int = DEFAULT_MAX_ARTIFACT_FILES,
    ) -> None:
        self._state_descriptor = -1
        self._root_descriptor = -1
        self.max_artifact_bytes = _positive_limit(max_artifact_bytes, "max_artifact_bytes")
        self.max_metadata_bytes = _positive_limit(max_metadata_bytes, "max_metadata_bytes")
        self.max_artifact_files = _positive_limit(max_artifact_files, "max_artifact_files")
        self.state_root = _canonical_state_root(state_root)
        self.root = self.state_root / "artifacts"
        try:
            self._state_descriptor = _open_directory_tree(self.state_root)
            root_descriptor = _open_directory_at(
                self._state_descriptor, "artifacts", create=True
            )
            assert root_descriptor is not None
            self._root_descriptor = root_descriptor
            for artifact_class in sorted(ARTIFACT_CLASSES):
                class_descriptor = _open_directory_at(
                    self._root_descriptor, artifact_class, create=True
                )
                assert class_descriptor is not None
                try:
                    for name in ("sha256", "metadata", "incoming"):
                        child = _open_directory_at(class_descriptor, name, create=True)
                        assert child is not None
                        os.close(child)
                finally:
                    os.close(class_descriptor)
            with self._exclusive_lock():
                self._cleanup_incoming()
        except Exception:
            self.close()
            raise

    @property
    def limits(self) -> Dict[str, int]:
        return {
            "max_artifact_bytes": self.max_artifact_bytes,
            "max_metadata_bytes": self.max_metadata_bytes,
            "max_artifact_files": self.max_artifact_files,
        }

    def close(self) -> None:
        for name in ("_root_descriptor", "_state_descriptor"):
            descriptor = getattr(self, name, -1)
            if isinstance(descriptor, int) and descriptor >= 0:
                try:
                    os.close(descriptor)
                except OSError:
                    pass
                setattr(self, name, -1)

    def __enter__(self) -> "ArtifactStore":
        return self

    def __exit__(self, *_args: Any) -> None:
        self.close()

    def __del__(self) -> None:
        self.close()

    @contextmanager
    def _exclusive_lock(self) -> Iterator[None]:
        flags = os.O_RDWR | os.O_CREAT
        if hasattr(os, "O_NOFOLLOW"):
            flags |= os.O_NOFOLLOW
        if hasattr(os, "O_NONBLOCK"):
            flags |= os.O_NONBLOCK
        if hasattr(os, "O_CLOEXEC"):
            flags |= os.O_CLOEXEC
        try:
            descriptor = os.open(".vault.lock", flags, 0o600, dir_fd=self._root_descriptor)
        except OSError as exc:
            raise ArtifactError("artifact vault lock is unsafe or unavailable") from exc
        try:
            details = os.fstat(descriptor)
            if not stat.S_ISREG(details.st_mode):
                raise ArtifactError("artifact vault lock must be a regular file")
            if details.st_nlink != 1:
                raise ArtifactError("artifact vault lock must have exactly one link")
            os.fchmod(descriptor, 0o600)
            fcntl.flock(descriptor, fcntl.LOCK_EX)
            yield
        finally:
            try:
                fcntl.flock(descriptor, fcntl.LOCK_UN)
            finally:
                os.close(descriptor)

    def _open_area(self, artifact_class: str, area: str) -> int:
        artifact_class = _validate_class(artifact_class)
        class_descriptor = _open_directory_at(
            self._root_descriptor, artifact_class, create=False
        )
        if class_descriptor is None:
            raise ArtifactError("artifact class directory is unavailable")
        try:
            area_descriptor = _open_directory_at(class_descriptor, area, create=False)
            if area_descriptor is None:
                raise ArtifactError("artifact storage area is unavailable")
            return area_descriptor
        finally:
            os.close(class_descriptor)

    def _open_prefix(
        self, artifact_class: str, area: str, digest: str, *, create: bool
    ) -> Optional[int]:
        area_descriptor = self._open_area(artifact_class, area)
        try:
            return _open_directory_at(area_descriptor, digest[:2], create=create)
        finally:
            os.close(area_descriptor)

    def _cleanup_incoming(self) -> None:
        def cleanup(descriptor: int) -> None:
            changed = False
            for name in os.listdir(descriptor):
                if not name.startswith(".incoming-"):
                    continue
                candidate = _open_regular_at(descriptor, name)
                if candidate is None:
                    continue
                os.close(candidate)
                os.unlink(name, dir_fd=descriptor)
                changed = True
            if changed:
                os.fsync(descriptor)

        for artifact_class in sorted(ARTIFACT_CLASSES):
            descriptor = self._open_area(artifact_class, "incoming")
            try:
                cleanup(descriptor)
            finally:
                os.close(descriptor)
            metadata_descriptor = self._open_area(artifact_class, "metadata")
            try:
                for prefix in os.listdir(metadata_descriptor):
                    if PREFIX_RE.fullmatch(prefix) is None:
                        continue
                    prefix_descriptor = _open_directory_at(
                        metadata_descriptor, prefix, create=False
                    )
                    if prefix_descriptor is None:
                        continue
                    try:
                        cleanup(prefix_descriptor)
                    finally:
                        os.close(prefix_descriptor)
            finally:
                os.close(metadata_descriptor)

    def _artifact_count(self) -> int:
        count = 0
        for artifact_class in sorted(ARTIFACT_CLASSES):
            area_descriptor = self._open_area(artifact_class, "metadata")
            try:
                for prefix in os.listdir(area_descriptor):
                    if PREFIX_RE.fullmatch(prefix) is None:
                        continue
                    prefix_descriptor = _open_directory_at(
                        area_descriptor, prefix, create=False
                    )
                    if prefix_descriptor is None:
                        continue
                    try:
                        count += sum(
                            1
                            for name in os.listdir(prefix_descriptor)
                            if name.endswith(".json")
                            and DIGEST_RE.fullmatch(name[:-5]) is not None
                        )
                    finally:
                        os.close(prefix_descriptor)
                    if count >= self.max_artifact_files:
                        return count
            finally:
                os.close(area_descriptor)
        return count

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
        if availability_state not in AVAILABILITY_STATES:
            raise ArtifactError("availability state is invalid")
        if byte_length is not None and (
            isinstance(byte_length, bool)
            or not isinstance(byte_length, int)
            or byte_length < 0
            or byte_length > self.max_artifact_bytes
        ):
            raise ArtifactError("artifact byte length is invalid or exceeds its limit")
        extension_value = copy.deepcopy(dict(extensions or {}))
        try:
            canonical_json(extension_value)
        except (TypeError, ValueError) as exc:
            raise ArtifactError("artifact extensions must be canonical JSON data") from exc
        snapshot = extension_value.get("dataset_snapshot")
        if snapshot is not None:
            if not isinstance(snapshot, Mapping) or not snapshot:
                raise ArtifactError("dataset_snapshot extension must be a non-empty object")
            snapshot_id = _first_string(
                snapshot, ["snapshot_id", "dataset_snapshot_id", "identifier"]
            )
            if snapshot_id is None:
                raise ArtifactError("dataset_snapshot extension requires a snapshot identifier")
            extension_value["dataset_snapshot"] = copy.deepcopy(dict(snapshot))
            extension_value["dataset_snapshot"]["snapshot_id"] = snapshot_id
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
            "extensions": extension_value,
        }
        record["record_digest"] = _record_digest(record)
        return record

    @staticmethod
    def _record_contract(record: Mapping[str, Any]) -> Dict[str, Any]:
        value = copy.deepcopy(dict(record))
        value.pop("record_digest", None)
        value.pop("availability", None)
        return value

    def _records_compatible(
        self, existing: Mapping[str, Any], proposed: Mapping[str, Any]
    ) -> bool:
        old = self._record_contract(existing)
        new = self._record_contract(proposed)
        if old.get("byte_length") is None:
            old["byte_length"] = new.get("byte_length")
        return old == new

    def _preflight_existing_record(
        self, existing: Mapping[str, Any], proposed: Mapping[str, Any]
    ) -> str:
        digest = str(proposed["digest"])
        artifact_class = str(proposed["artifact_class"])
        errors = self._metadata_errors(existing, digest, artifact_class)
        if errors:
            raise ArtifactError(
                "existing artifact metadata fails integrity verification: "
                + ";".join(errors)
            )
        if not self._records_compatible(existing, proposed):
            raise ArtifactError("artifact metadata conflicts with an existing digest")
        state = existing.get("availability", {}).get("state")
        proposed_state = proposed.get("availability", {}).get("state")
        if state == proposed_state and state in {"available", "missing"}:
            return str(state)
        if state == "missing" and proposed_state == "available":
            return "activate_missing"
        raise ArtifactError(
            "artifact metadata forbids automatic reactivation from %s" % state
        )

    def _atomic_record_write(self, record: Mapping[str, Any]) -> None:
        digest = str(record["digest"])
        artifact_class = str(record["artifact_class"])
        prefix_descriptor = self._open_prefix(
            artifact_class, "metadata", digest, create=True
        )
        assert prefix_descriptor is not None
        temporary = ".incoming-" + uuid.uuid4().hex
        descriptor = -1
        try:
            flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
            if hasattr(os, "O_NOFOLLOW"):
                flags |= os.O_NOFOLLOW
            if hasattr(os, "O_CLOEXEC"):
                flags |= os.O_CLOEXEC
            descriptor = os.open(temporary, flags, 0o600, dir_fd=prefix_descriptor)
            details = os.fstat(descriptor)
            if not stat.S_ISREG(details.st_mode) or details.st_nlink != 1:
                raise ArtifactError("artifact metadata staging file is unsafe")
            os.fchmod(descriptor, 0o600)
            value = (canonical_json(record) + "\n").encode("utf-8")
            if len(value) > self.max_metadata_bytes:
                raise ArtifactError("artifact metadata exceeds configured byte limit")
            _write_all(descriptor, value)
            os.fsync(descriptor)
            os.close(descriptor)
            descriptor = -1
            os.rename(
                temporary,
                digest + ".json",
                src_dir_fd=prefix_descriptor,
                dst_dir_fd=prefix_descriptor,
            )
            os.fsync(prefix_descriptor)
        finally:
            if descriptor >= 0:
                os.close(descriptor)
            try:
                os.unlink(temporary, dir_fd=prefix_descriptor)
            except FileNotFoundError:
                pass
            os.close(prefix_descriptor)

    def _write_record(self, record: Mapping[str, Any]) -> Dict[str, Any]:
        existing = self.metadata(str(record["digest"]), str(record["artifact_class"]))
        if existing is not None:
            disposition = self._preflight_existing_record(existing, record)
            if disposition in {"available", "missing"}:
                return copy.deepcopy(existing)
        elif self._artifact_count() >= self.max_artifact_files:
            raise ArtifactError("artifact vault exceeds configured file limit")
        self._atomic_record_write(record)
        return copy.deepcopy(dict(record))

    def _stage_stream(
        self, stream: BinaryIO, artifact_class: str
    ) -> Tuple[int, str, str, int]:
        incoming_descriptor = self._open_area(artifact_class, "incoming")
        temporary = ".incoming-" + uuid.uuid4().hex
        descriptor = -1
        digest = hashlib.sha256()
        length = 0
        try:
            flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
            if hasattr(os, "O_NOFOLLOW"):
                flags |= os.O_NOFOLLOW
            if hasattr(os, "O_CLOEXEC"):
                flags |= os.O_CLOEXEC
            descriptor = os.open(temporary, flags, 0o600, dir_fd=incoming_descriptor)
            details = os.fstat(descriptor)
            if not stat.S_ISREG(details.st_mode) or details.st_nlink != 1:
                raise ArtifactError("artifact content staging file is unsafe")
            os.fchmod(descriptor, 0o600)
            while True:
                chunk = stream.read(STREAM_CHUNK_BYTES)
                if chunk == b"":
                    break
                if chunk is None:
                    raise ArtifactError("artifact stream returned no bytes before EOF")
                if not isinstance(chunk, (bytes, bytearray, memoryview)):
                    raise ArtifactError("artifact stream must produce bytes")
                value = bytes(chunk)
                length += len(value)
                if length > self.max_artifact_bytes:
                    raise ArtifactError("artifact exceeds configured byte limit")
                digest.update(value)
                _write_all(descriptor, value)
            os.fsync(descriptor)
            os.close(descriptor)
            descriptor = -1
            return incoming_descriptor, temporary, digest.hexdigest(), length
        except Exception:
            if descriptor >= 0:
                os.close(descriptor)
            try:
                os.unlink(temporary, dir_fd=incoming_descriptor)
            except FileNotFoundError:
                pass
            os.close(incoming_descriptor)
            raise

    def _publish_staged(
        self,
        incoming_descriptor: int,
        temporary: str,
        digest: str,
        byte_length: int,
        artifact_class: str,
    ) -> None:
        prefix_descriptor = self._open_prefix(
            artifact_class, "sha256", digest, create=True
        )
        assert prefix_descriptor is not None
        try:
            existing = _open_regular_at(prefix_descriptor, digest)
            if existing is not None:
                try:
                    existing_digest, existing_length = _hash_descriptor(
                        existing, self.max_artifact_bytes
                    )
                finally:
                    os.close(existing)
                if existing_digest != digest or existing_length != byte_length:
                    raise ArtifactError("existing artifact bytes fail their content address")
                os.unlink(temporary, dir_fd=incoming_descriptor)
                os.fsync(incoming_descriptor)
                return
            os.rename(
                temporary,
                digest,
                src_dir_fd=incoming_descriptor,
                dst_dir_fd=prefix_descriptor,
            )
            os.fsync(prefix_descriptor)
            os.fsync(incoming_descriptor)
        finally:
            os.close(prefix_descriptor)

    def put_stream(
        self,
        stream: BinaryIO,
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
        if not hasattr(stream, "read"):
            raise ArtifactError("artifact stream must provide read()")
        values = dict(metadata or {})
        artifact_class = _validate_class(kind or str(values.get("artifact_class", artifact_class)))
        media_type = str(values.get("media_type", media_type))
        privacy_class = str(values.get("privacy_class", privacy_class))
        export_class = str(values.get("export_class", export_class))
        source = source if source is not None else values.get("source")
        license = license if license is not None else values.get("license")
        consent = consent if consent is not None else values.get("consent")
        retention = retention if retention is not None else values.get("retention")
        derivation = derivation if derivation is not None else values.get("derivation")
        extensions = extensions if extensions is not None else values.get("extensions")
        with self._exclusive_lock():
            incoming, temporary, digest, length = self._stage_stream(stream, artifact_class)
            try:
                record = self._build_record(
                    digest,
                    length,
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
                if len((canonical_json(record) + "\n").encode("utf-8")) > self.max_metadata_bytes:
                    raise ArtifactError("artifact metadata exceeds configured byte limit")
                existing = self.metadata(digest, artifact_class)
                if existing is not None:
                    self._preflight_existing_record(existing, record)
                if existing is None and self._artifact_count() >= self.max_artifact_files:
                    raise ArtifactError("artifact vault exceeds configured file limit")
                self._publish_staged(
                    incoming, temporary, digest, length, artifact_class
                )
                temporary = ""
                return self._write_record(record)
            finally:
                if temporary:
                    try:
                        os.unlink(temporary, dir_fd=incoming)
                    except FileNotFoundError:
                        pass
                os.close(incoming)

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
        return self.put_stream(
            io.BytesIO(bytes(content)),
            metadata,
            artifact_class=artifact_class,
            kind=kind,
            media_type=media_type,
            privacy_class=privacy_class,
            export_class=export_class,
            source=source,
            license=license,
            consent=consent,
            retention=retention,
            derivation=derivation,
            extensions=extensions,
        )

    def put_file(self, source_path: Union[str, Path], **metadata: Any) -> Dict[str, Any]:
        path = Path(source_path).expanduser()
        try:
            descriptor = os.open(os.fspath(path), _READ_FLAGS)
        except OSError as exc:
            raise ArtifactError("artifact source must be a regular, non-symlink file") from exc
        try:
            details = os.fstat(descriptor)
            if not stat.S_ISREG(details.st_mode):
                raise ArtifactError("artifact source must be a regular, non-symlink file")
            with os.fdopen(descriptor, "rb", closefd=False) as stream:
                return self.put_stream(stream, **metadata)
        finally:
            os.close(descriptor)

    def put_verified_descriptor(
        self,
        descriptor: int,
        expected_sha256: str,
        expected_bytes: int,
        metadata: Optional[Mapping[str, Any]] = None,
        **fields: Any
    ) -> Dict[str, Any]:
        """Publish one already-pinned regular file with exact expected custody.

        The caller descriptor is neither moved nor closed. ``pread`` gives the
        duplicated descriptor an independent logical read position, so the
        caller's current offset is preserved. Expected digest and length are
        enforced against the bytes in the vault's own staging file before any
        content or metadata publication.
        """

        expected_sha256 = _validate_digest(expected_sha256)
        if (
            isinstance(expected_bytes, bool)
            or not isinstance(expected_bytes, int)
            or expected_bytes < 0
            or expected_bytes > self.max_artifact_bytes
        ):
            raise ArtifactError("expected artifact byte length is invalid or exceeds its limit")
        if isinstance(descriptor, bool) or not isinstance(descriptor, int) or descriptor < 0:
            raise ArtifactError("artifact descriptor must be an open integer descriptor")
        try:
            duplicate = os.dup(descriptor)
        except OSError as exc:
            raise ArtifactError("artifact descriptor is unavailable") from exc
        incoming = -1
        temporary = ""
        try:
            before = os.fstat(duplicate)
            if not stat.S_ISREG(before.st_mode) or before.st_nlink != 1:
                raise ArtifactError(
                    "artifact descriptor must be a single-link regular file"
                )
            if before.st_size != expected_bytes:
                raise ArtifactError("artifact descriptor length differs from expected bytes")
            try:
                os.lseek(duplicate, 0, os.SEEK_CUR)
            except OSError as exc:
                raise ArtifactError("artifact descriptor must be seekable") from exc
            values = dict(metadata or {})
            values.update(fields)
            artifact_class = _validate_class(
                str(values.pop("artifact_class", values.pop("kind", "raw")))
            )
            media_type = str(values.pop("media_type", "application/octet-stream"))
            privacy_class = str(values.pop("privacy_class", "private_media"))
            export_class = str(values.pop("export_class", "never"))
            source = values.pop("source", None)
            license_info = values.pop("license", None)
            consent = values.pop("consent", None)
            retention = values.pop("retention", None)
            derivation = values.pop("derivation", None)
            extensions = values.pop("extensions", None)
            if values:
                raise ArtifactError("unknown verified descriptor metadata fields")
            with self._exclusive_lock():
                incoming, temporary, observed_digest, observed_length = self._stage_stream(
                    _PreadStream(duplicate), artifact_class
                )
                after = os.fstat(duplicate)
                before_identity = (
                    before.st_dev,
                    before.st_ino,
                    before.st_size,
                    getattr(before, "st_mtime_ns", int(before.st_mtime * 1_000_000_000)),
                    getattr(before, "st_ctime_ns", int(before.st_ctime * 1_000_000_000)),
                    before.st_nlink,
                )
                after_identity = (
                    after.st_dev,
                    after.st_ino,
                    after.st_size,
                    getattr(after, "st_mtime_ns", int(after.st_mtime * 1_000_000_000)),
                    getattr(after, "st_ctime_ns", int(after.st_ctime * 1_000_000_000)),
                    after.st_nlink,
                )
                if before_identity != after_identity:
                    raise ArtifactError("artifact descriptor changed during verified staging")
                if observed_digest != expected_sha256 or observed_length != expected_bytes:
                    raise ArtifactError("artifact descriptor digest or length differs from expected custody")
                record = self._build_record(
                    observed_digest,
                    observed_length,
                    artifact_class=artifact_class,
                    media_type=media_type,
                    privacy_class=privacy_class,
                    export_class=export_class,
                    source=source,
                    license_info=license_info,
                    consent=consent,
                    retention=retention,
                    derivation=derivation,
                    availability_state="available",
                    availability_reason=None,
                    extensions=extensions,
                )
                if len((canonical_json(record) + "\n").encode("utf-8")) > self.max_metadata_bytes:
                    raise ArtifactError("artifact metadata exceeds configured byte limit")
                existing = self.metadata(observed_digest, artifact_class)
                if existing is not None:
                    self._preflight_existing_record(existing, record)
                if existing is None and self._artifact_count() >= self.max_artifact_files:
                    raise ArtifactError("artifact vault exceeds configured file limit")
                self._publish_staged(
                    incoming,
                    temporary,
                    observed_digest,
                    observed_length,
                    artifact_class,
                )
                temporary = ""
                return self._write_record(record)
        finally:
            if incoming >= 0:
                if temporary:
                    try:
                        os.unlink(temporary, dir_fd=incoming)
                    except FileNotFoundError:
                        pass
                os.close(incoming)
            os.close(duplicate)

    def put(self, content: Any, **metadata: Any) -> Dict[str, Any]:
        if isinstance(content, (str, Path)):
            return self.put_file(content, **metadata)
        if hasattr(content, "read"):
            return self.put_stream(content, **metadata)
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
        with self._exclusive_lock():
            descriptor = self._open_content_descriptor(digest, artifact_class)
            if descriptor is not None:
                os.close(descriptor)
                raise ArtifactError("cannot register present artifact bytes as missing")
            return self._write_record(record)

    def _open_content_descriptor(
        self, digest: str, artifact_class: str
    ) -> Optional[int]:
        prefix_descriptor = self._open_prefix(
            artifact_class, "sha256", digest, create=False
        )
        if prefix_descriptor is None:
            return None
        try:
            return _open_regular_at(prefix_descriptor, digest)
        finally:
            os.close(prefix_descriptor)

    def metadata(self, digest: str, artifact_class: str = "raw") -> Optional[Dict[str, Any]]:
        digest = _validate_digest(digest)
        artifact_class = _validate_class(artifact_class)
        prefix_descriptor = self._open_prefix(
            artifact_class, "metadata", digest, create=False
        )
        if prefix_descriptor is None:
            return None
        try:
            descriptor = _open_regular_at(prefix_descriptor, digest + ".json")
            if descriptor is None:
                return None
            try:
                raw = _read_descriptor(descriptor, self.max_metadata_bytes)
            finally:
                os.close(descriptor)
        finally:
            os.close(prefix_descriptor)
        try:
            value = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ArtifactError("artifact metadata is invalid JSON") from exc
        if not isinstance(value, dict):
            raise ArtifactError("artifact metadata must be an object")
        return value

    def _metadata_errors(
        self, metadata: Mapping[str, Any], digest: str, artifact_class: str
    ) -> List[str]:
        errors: List[str] = []
        if metadata.get("schema_version") != ARTIFACT_SCHEMA_VERSION:
            errors.append("metadata_schema_mismatch")
        if (
            metadata.get("digest") != digest
            or metadata.get("artifact_class") != artifact_class
            or metadata.get("digest_algorithm") != "sha256"
            or metadata.get("artifact_id") != self.artifact_id(digest, artifact_class)
        ):
            errors.append("metadata_identity_mismatch")
        try:
            valid_record_digest = metadata.get("record_digest") == _record_digest(metadata)
        except (TypeError, ValueError):
            valid_record_digest = False
        if not valid_record_digest:
            errors.append("metadata_digest_mismatch")
        byte_length = metadata.get("byte_length")
        if byte_length is not None and (
            isinstance(byte_length, bool)
            or not isinstance(byte_length, int)
            or byte_length < 0
            or byte_length > self.max_artifact_bytes
        ):
            errors.append("metadata_length_invalid")
        availability = metadata.get("availability")
        if (
            not isinstance(availability, Mapping)
            or availability.get("state") not in AVAILABILITY_STATES
        ):
            errors.append("metadata_availability_invalid")
        return errors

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
        metadata: Optional[Dict[str, Any]]
        try:
            metadata = self.metadata(digest, artifact_class)
        except ArtifactError:
            metadata = None
            errors.append("metadata_invalid")
        if metadata is None and "metadata_invalid" not in errors:
            errors.append("metadata_missing")
        elif metadata is not None:
            errors.extend(self._metadata_errors(metadata, digest, artifact_class))
        exists = False
        content_length: Optional[int] = None
        try:
            descriptor = self._open_content_descriptor(digest, artifact_class)
        except ArtifactError:
            descriptor = None
            errors.append("content_path_unsafe")
            errors.append("content_path_symlink")
        if descriptor is not None:
            exists = True
            try:
                actual_digest, content_length = _hash_descriptor(
                    descriptor, self.max_artifact_bytes
                )
            except ArtifactError:
                errors.append("content_limit_exceeded")
                actual_digest, content_length = None, None
            finally:
                os.close(descriptor)
            if actual_digest != digest:
                errors.append("content_digest_mismatch")
            if (
                metadata is not None
                and metadata.get("byte_length") is not None
                and metadata.get("byte_length") != content_length
            ):
                errors.append("content_length_mismatch")
        elif "content_path_unsafe" not in errors:
            errors.append("content_missing")
        recorded_state = (
            metadata.get("availability", {}).get("state")
            if isinstance(metadata, Mapping)
            and isinstance(metadata.get("availability"), Mapping)
            else None
        )
        integrity_errors = {
            "content_digest_mismatch",
            "content_length_mismatch",
            "content_limit_exceeded",
            "content_path_unsafe",
            "metadata_invalid",
            "metadata_digest_mismatch",
            "metadata_identity_mismatch",
            "metadata_schema_mismatch",
            "metadata_length_invalid",
            "metadata_availability_invalid",
        }
        if integrity_errors.intersection(errors):
            state, reason = "quarantined", "integrity_verification_failed"
        elif recorded_state in {"withdrawn", "unavailable", "quarantined"}:
            state = str(recorded_state)
            reason = metadata.get("availability", {}).get("reason")
        elif metadata is None and exists:
            state, reason = "partial", "metadata_not_published"
        elif metadata is None:
            state, reason = "missing", "resource_not_present"
        elif not exists and recorded_state == "missing":
            state = "missing"
            reason = metadata.get("availability", {}).get("reason") or "resource_not_present"
        elif not exists and metadata is not None:
            state, reason = "partial", "published_content_missing"
        elif recorded_state == "missing" and exists:
            state, reason = "quarantined", "availability_record_conflict"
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

    @contextmanager
    def open_verified_descriptor(
        self, digest: str, artifact_class: str = "raw"
    ) -> Iterator[Tuple[int, Dict[str, Any]]]:
        """Yield one borrowed, rewindable descriptor after exact vault verification.

        The vault lock remains held for the complete caller context.  The same
        descriptor that is hashed is rewound and yielded, so a streaming
        consumer never has to reopen a path or load the artifact into memory.
        The caller must not close the borrowed descriptor.  Identity and file
        metadata are checked again before the context exits.
        """

        digest = _validate_digest(digest)
        artifact_class = _validate_class(artifact_class)
        descriptor = -1
        with self._exclusive_lock():
            metadata = self.metadata(digest, artifact_class)
            if metadata is None:
                raise ArtifactUnavailableError("artifact metadata is missing")
            metadata_errors = self._metadata_errors(
                metadata, digest, artifact_class
            )
            if metadata_errors:
                raise ArtifactError(
                    "artifact integrity verification failed: "
                    + ";".join(metadata_errors)
                )
            state = metadata.get("availability", {}).get("state")
            if state != "available":
                if state in {"missing", "unavailable", "withdrawn", "partial"}:
                    raise ArtifactUnavailableError("artifact is %s" % state)
                raise ArtifactError("artifact is quarantined")
            opened_descriptor = self._open_content_descriptor(
                digest, artifact_class
            )
            if opened_descriptor is None:
                raise ArtifactUnavailableError("artifact is partial")
            descriptor = opened_descriptor
            try:
                before = os.fstat(descriptor)
                if (
                    not stat.S_ISREG(before.st_mode)
                    or before.st_nlink != 1
                    or (
                        hasattr(os, "geteuid")
                        and before.st_uid != os.geteuid()
                    )
                ):
                    raise ArtifactError("artifact content descriptor is unsafe")
                os.lseek(descriptor, 0, os.SEEK_SET)
                observed_digest, observed_bytes = _hash_descriptor(
                    descriptor, self.max_artifact_bytes
                )
                if (
                    observed_digest != digest
                    or observed_bytes != metadata.get("byte_length")
                ):
                    raise ArtifactError("artifact integrity verification failed")
                os.lseek(descriptor, 0, os.SEEK_SET)
                yield descriptor, copy.deepcopy(metadata)
                after = os.fstat(descriptor)
                identity_fields = (
                    "st_dev",
                    "st_ino",
                    "st_size",
                    "st_mtime_ns",
                    "st_ctime_ns",
                    "st_nlink",
                )
                if any(
                    getattr(before, field) != getattr(after, field)
                    for field in identity_fields
                ):
                    raise ArtifactError("artifact changed while it was open")
            finally:
                if descriptor >= 0:
                    os.close(descriptor)

    def read_bytes(self, digest: str, artifact_class: str = "raw") -> bytes:
        digest = _validate_digest(digest)
        artifact_class = _validate_class(artifact_class)
        metadata = self.metadata(digest, artifact_class)
        if metadata is None:
            raise ArtifactUnavailableError("artifact metadata is missing")
        metadata_errors = self._metadata_errors(metadata, digest, artifact_class)
        if metadata_errors:
            raise ArtifactError(
                "artifact integrity verification failed: " + ";".join(metadata_errors)
            )
        state = metadata.get("availability", {}).get("state")
        if state != "available":
            if state in {"missing", "unavailable", "withdrawn", "partial"}:
                raise ArtifactUnavailableError("artifact is %s" % state)
            raise ArtifactError("artifact is quarantined")
        descriptor = self._open_content_descriptor(digest, artifact_class)
        if descriptor is None:
            raise ArtifactUnavailableError("artifact is partial")
        try:
            raw = _read_descriptor(descriptor, self.max_artifact_bytes)
        finally:
            os.close(descriptor)
        if _digest_bytes(raw) != digest or metadata.get("byte_length") != len(raw):
            raise ArtifactError("artifact integrity verification failed")
        return raw

    get_bytes = read_bytes

    def list_metadata(self, artifact_class: Optional[str] = None) -> List[Dict[str, Any]]:
        classes = [_validate_class(artifact_class)] if artifact_class else sorted(ARTIFACT_CLASSES)
        records: List[Dict[str, Any]] = []
        for selected in classes:
            area_descriptor = self._open_area(selected, "metadata")
            try:
                prefixes = sorted(
                    name
                    for name in os.listdir(area_descriptor)
                    if PREFIX_RE.fullmatch(name) is not None
                )
            finally:
                os.close(area_descriptor)
            for prefix in prefixes:
                prefix_descriptor = self._open_prefix(
                    selected, "metadata", prefix + ("0" * 62), create=False
                )
                if prefix_descriptor is None:
                    continue
                try:
                    digests = sorted(
                        name[:-5]
                        for name in os.listdir(prefix_descriptor)
                        if name.endswith(".json")
                        and DIGEST_RE.fullmatch(name[:-5]) is not None
                    )
                finally:
                    os.close(prefix_descriptor)
                for digest in digests:
                    record = self.metadata(digest, selected)
                    if record is not None:
                        records.append(record)
        return records


ArtifactRepository = ArtifactStore
