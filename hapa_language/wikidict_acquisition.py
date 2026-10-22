"""Fail-closed, resumable custody for immutable WikiDict source objects.

This module intentionally has no general URL, ref, path, or archive argument.
Production repositories come only from the validated source catalog.  Bounded
test fixtures come only from a configured fixture root and a closed manifest.
Git objects are streamed into private staging, verified twice, and published to
the artifact vault only after the complete requested closure has passed.
"""

from __future__ import annotations

import copy
import fcntl
import hashlib
import json
import os
import re
import select
import shutil
import stat
import subprocess
import time
import uuid
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Dict, Iterator, List, Mapping, Optional, Sequence, Tuple, Union

from .artifacts import ArtifactError, ArtifactStore
from .constants import asset_root
from .events import canonical_json, utc_now
from .wikidict_catalog import GIT_OID_RE, validate_wikidict_source_catalog


ACQUISITION_SCHEMA_VERSION = "hapa.language.wikidict-acquisition.v1"
SNAPSHOT_SCHEMA_VERSION = "hapa.language.wikidict-object-snapshot.v1"
FIXTURE_SCHEMA_VERSION = "hapa.language.wikidict-local-fixture.v1"
DEFAULT_MAX_OBJECT_BYTES = 2 * 1024 * 1024 * 1024
DEFAULT_MAX_TOTAL_BYTES = 8 * 1024 * 1024 * 1024
DEFAULT_MAX_OBJECTS = 256
DEFAULT_MAX_GIT_ADMIN_FILES = 100_000
DEFAULT_MINIMUM_FREE_BYTES = 8 * 1024 * 1024 * 1024
DEFAULT_GIT_COMMAND_TIMEOUT_SECONDS = 300
DEFAULT_GIT_STREAM_TIMEOUT_SECONDS = 3600
PINNED_DUMP_DECISION_ID = "wikidict-refresh-20260701-page-pageprops-redirect-v1"
PINNED_DUMP_RECORDS_SHA256 = "3594511d6571d268732d5ed69234d8ea83fbb4d5c132927c287d323081af1620"
CHUNK_BYTES = 1024 * 1024
SAFE_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
DIGEST_RE = re.compile(r"^[0-9a-f]{64}$")
ROLE_ORDER = {"license": 0, "readme": 1, "data": 2}
CATALOG_LANGUAGES = ["en", "it", "ja", "zh", "vi", "ko"]
CATALOG_SCOPE = "pinned_catalog_37_logical_33_unique"
FIXTURE_SCOPE = "bounded_local_fixture_not_release_data"
TRUTH_BOUNDARY = "interwiki_title_alignment_not_lexical_equivalence"

_DIRECTORY_FLAGS = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0)
_DIRECTORY_FLAGS |= getattr(os, "O_NOFOLLOW", 0)
_DIRECTORY_FLAGS |= getattr(os, "O_NONBLOCK", 0)
_DIRECTORY_FLAGS |= getattr(os, "O_CLOEXEC", 0)
_READ_FLAGS = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
_READ_FLAGS |= getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_CLOEXEC", 0)


class AcquisitionError(RuntimeError):
    """A source, custody, or integrity boundary failed closed."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


class AcquisitionInterrupted(RuntimeError):
    """Test/worker interruption; resumable state is deliberately retained."""


def _sha256_json(value: Mapping[str, Any]) -> str:
    return hashlib.sha256(canonical_json(value).encode("utf-8")).hexdigest()


def _receipt_digest(value: Mapping[str, Any]) -> str:
    return _sha256_json({key: item for key, item in value.items() if key != "receipt_digest"})


def _safe_id(value: Any, field: str) -> str:
    if not isinstance(value, str) or SAFE_ID_RE.fullmatch(value) is None:
        raise AcquisitionError("invalid_identifier", "%s must be a bounded safe identifier" % field)
    return value


def _digest(value: Any, field: str) -> str:
    if not isinstance(value, str) or DIGEST_RE.fullmatch(value) is None:
        raise AcquisitionError("invalid_digest", "%s must be a lowercase SHA-256 digest" % field)
    return value


def _oid(value: Any, field: str) -> str:
    if not isinstance(value, str) or GIT_OID_RE.fullmatch(value) is None:
        raise AcquisitionError("moving_or_invalid_ref", "%s must be a full Git object ID" % field)
    return value


def _positive(value: Any, field: str, *, allow_zero: bool = False) -> int:
    minimum = 0 if allow_zero else 1
    if isinstance(value, bool) or not isinstance(value, int) or value < minimum:
        raise AcquisitionError("invalid_limit", "%s is outside its integer range" % field)
    return value


def _safe_git_path(value: Any, field: str) -> str:
    if not isinstance(value, str) or not value:
        raise AcquisitionError("unsafe_path", "%s must be a bounded Git path" % field)
    try:
        encoded = value.encode("utf-8")
    except UnicodeEncodeError as exc:
        raise AcquisitionError(
            "unsafe_path", "%s must be valid UTF-8" % field
        ) from exc
    if len(encoded) > 4096 or any(ord(character) < 0x20 or ord(character) == 0x7F for character in value):
        raise AcquisitionError(
            "unsafe_path", "%s contains a control character or exceeds its limit" % field
        )
    parts = value.split("/")
    if value.startswith("/") or "\\" in value or any(part in {"", ".", ".."} for part in parts):
        raise AcquisitionError("unsafe_path", "%s contains traversal or a non-normal path" % field)
    return value


def _canonical_root(path: Union[str, Path], *, create: bool) -> Path:
    raw = Path(path).expanduser()
    if not raw.is_absolute():
        raw = Path(os.path.abspath(os.fspath(raw)))
    if create:
        raw.mkdir(mode=0o700, parents=True, exist_ok=True)
    try:
        selected = os.lstat(raw)
    except FileNotFoundError as exc:
        raise AcquisitionError("unsafe_root", "configured root is unavailable") from exc
    if stat.S_ISLNK(selected.st_mode) or not stat.S_ISDIR(selected.st_mode):
        raise AcquisitionError("unsafe_root", "selected root must be a real directory entry")
    canonical = Path(os.path.realpath(raw))
    current = Path(canonical.anchor)
    for part in canonical.parts[1:]:
        current = current / part
        details = os.lstat(current)
        if stat.S_ISLNK(details.st_mode) or not stat.S_ISDIR(details.st_mode):
            raise AcquisitionError("unsafe_root", "physical roots must contain only real directories")
    if create:
        os.chmod(canonical, 0o700)
    return canonical


def _contained_repository(root: Path, relative: Path) -> Path:
    if relative.is_absolute() or ".." in relative.parts:
        raise AcquisitionError("unsafe_path", "repository path escapes its configured root")
    selected = root / relative
    current = root
    for part in relative.parts:
        current = current / part
        try:
            details = os.lstat(current)
        except FileNotFoundError as exc:
            raise AcquisitionError("source_unavailable", "configured fixture repository is absent") from exc
        if stat.S_ISLNK(details.st_mode):
            raise AcquisitionError("symlink_rejected", "fixture repositories cannot contain symbolic path components")
        if current == selected and not stat.S_ISDIR(details.st_mode):
            code = "archive_mode_rejected" if stat.S_ISREG(details.st_mode) else "non_directory_rejected"
            raise AcquisitionError(code, "only real Git repository directories are accepted")
    resolved = Path(os.path.realpath(selected))
    try:
        resolved.relative_to(root)
    except ValueError as exc:
        raise AcquisitionError("unsafe_path", "fixture repository escapes its configured root") from exc
    return resolved


def _open_directory_path(path: Path) -> int:
    if not path.is_absolute():
        raise AcquisitionError("unsafe_state", "managed state path must be absolute")
    try:
        descriptor = os.open(os.path.sep, _DIRECTORY_FLAGS)
    except OSError as exc:
        raise AcquisitionError("unsafe_state", "filesystem root could not be pinned") from exc
    try:
        for component in path.parts[1:]:
            if component in {"", ".", ".."} or os.path.sep in component:
                raise AcquisitionError("unsafe_state", "managed state path is invalid")
            try:
                child = os.open(component, _DIRECTORY_FLAGS, dir_fd=descriptor)
            except OSError as exc:
                raise AcquisitionError("unsafe_state", "managed state directory is unsafe") from exc
            details = os.fstat(child)
            if not stat.S_ISDIR(details.st_mode):
                os.close(child)
                raise AcquisitionError("unsafe_state", "managed state path is not a directory")
            os.close(descriptor)
            descriptor = child
        return descriptor
    except Exception:
        os.close(descriptor)
        raise


def _open_directory_at(parent: int, name: str) -> int:
    try:
        descriptor = os.open(name, _DIRECTORY_FLAGS, dir_fd=parent)
    except OSError as exc:
        raise AcquisitionError("managed_state_replaced", "managed acquisition directory is unsafe") from exc
    details = os.fstat(descriptor)
    if not stat.S_ISDIR(details.st_mode):
        os.close(descriptor)
        raise AcquisitionError("managed_state_replaced", "managed acquisition component is not a directory")
    return descriptor


def _open_regular_at(parent: int, name: str) -> Optional[int]:
    try:
        descriptor = os.open(name, _READ_FLAGS, dir_fd=parent)
    except FileNotFoundError:
        return None
    except OSError as exc:
        raise AcquisitionError("unsafe_state", "managed acquisition file is unsafe") from exc
    details = os.fstat(descriptor)
    if not stat.S_ISREG(details.st_mode) or details.st_nlink != 1:
        os.close(descriptor)
        raise AcquisitionError("unsafe_state", "managed acquisition file must be single-link regular custody")
    return descriptor


def _descriptor_path(descriptor: int) -> Path:
    """Return the kernel's current path for one pinned descriptor."""

    if hasattr(fcntl, "F_GETPATH"):
        try:
            raw = fcntl.fcntl(descriptor, fcntl.F_GETPATH, b"\0" * 1024)
            value = raw.split(b"\0", 1)[0].decode("utf-8")
            if value:
                return Path(value)
        except (OSError, UnicodeDecodeError, ValueError):
            pass
    proc = Path("/proc/self/fd") / str(descriptor)
    try:
        value = os.readlink(proc)
    except OSError as exc:
        raise AcquisitionError(
            "managed_state_unaddressable",
            "a pinned managed directory cannot be addressed safely",
        ) from exc
    if value.endswith(" (deleted)"):
        raise AcquisitionError(
            "managed_state_replaced", "a pinned managed directory was deleted"
        )
    return Path(value)


def _atomic_json_at(parent: int, name: str, value: Mapping[str, Any]) -> None:
    temporary = ".incoming-" + uuid.uuid4().hex
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
    flags |= getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_CLOEXEC", 0)
    descriptor = -1
    try:
        existing = _open_regular_at(parent, name)
        if existing is not None:
            os.close(existing)
        descriptor = os.open(temporary, flags, 0o600, dir_fd=parent)
        details = os.fstat(descriptor)
        if not stat.S_ISREG(details.st_mode) or details.st_nlink != 1:
            raise AcquisitionError("unsafe_state", "receipt staging must be single-link regular custody")
        raw = (canonical_json(value) + "\n").encode("utf-8")
        view = memoryview(raw)
        while view:
            written = os.write(descriptor, view)
            if written <= 0:
                raise AcquisitionError("write_stalled", "receipt write made no progress")
            view = view[written:]
        os.fchmod(descriptor, 0o600)
        os.fsync(descriptor)
        os.close(descriptor)
        descriptor = -1
        os.rename(temporary, name, src_dir_fd=parent, dst_dir_fd=parent)
        os.fsync(parent)
    except Exception:
        if descriptor >= 0:
            os.close(descriptor)
        try:
            os.unlink(temporary, dir_fd=parent)
        except OSError:
            pass
        raise


def _read_json_at(parent: int, name: str, *, maximum: int = 4 * 1024 * 1024) -> Optional[Dict[str, Any]]:
    descriptor = _open_regular_at(parent, name)
    if descriptor is None:
        return None
    try:
        raw = bytearray()
        while True:
            chunk = os.read(descriptor, min(CHUNK_BYTES, maximum - len(raw) + 1))
            if not chunk:
                break
            raw.extend(chunk)
            if len(raw) > maximum:
                raise AcquisitionError("oversize", "managed JSON exceeds its byte ceiling")
    finally:
        os.close(descriptor)
    try:
        result = json.loads(bytes(raw).decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise AcquisitionError("invalid_json", "managed JSON is invalid") from exc
    if not isinstance(result, dict):
        raise AcquisitionError("invalid_json", "managed JSON must be an object")
    return result


def _read_json_file(path: Path, *, maximum: int = 4 * 1024 * 1024) -> Dict[str, Any]:
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    try:
        descriptor = os.open(path, flags)
    except OSError as exc:
        raise AcquisitionError("unsafe_state", "managed JSON is unsafe or unavailable") from exc
    try:
        details = os.fstat(descriptor)
        if not stat.S_ISREG(details.st_mode) or details.st_nlink != 1:
            raise AcquisitionError("unsafe_state", "managed JSON must be a single-link regular file")
        raw = bytearray()
        while True:
            chunk = os.read(descriptor, min(CHUNK_BYTES, maximum - len(raw) + 1))
            if not chunk:
                break
            raw.extend(chunk)
            if len(raw) > maximum:
                raise AcquisitionError("oversize", "managed JSON exceeds its byte ceiling")
    finally:
        os.close(descriptor)
    try:
        result = json.loads(bytes(raw).decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise AcquisitionError("invalid_json", "managed JSON is invalid") from exc
    if not isinstance(result, dict):
        raise AcquisitionError("invalid_json", "managed JSON must be an object")
    return result


class WikidictAcquisitionManager:
    """Acquire the closed catalog or a configured bounded local Git fixture."""

    def __init__(
        self,
        state_root: Union[str, Path],
        catalog: Mapping[str, Any],
        *,
        fixture_root: Optional[Union[str, Path]] = None,
        artifact_store: Optional[ArtifactStore] = None,
        max_object_bytes: int = DEFAULT_MAX_OBJECT_BYTES,
        max_total_bytes: int = DEFAULT_MAX_TOTAL_BYTES,
        max_objects: int = DEFAULT_MAX_OBJECTS,
        minimum_free_bytes: int = DEFAULT_MINIMUM_FREE_BYTES,
        git_command_timeout_seconds: int = DEFAULT_GIT_COMMAND_TIMEOUT_SECONDS,
        git_stream_timeout_seconds: int = DEFAULT_GIT_STREAM_TIMEOUT_SECONDS,
    ) -> None:
        self._state_descriptor = -1
        self._root_descriptor = -1
        self._component_descriptors: Dict[str, int] = {}
        self._managed_identities: Dict[str, Tuple[int, int]] = {}
        self.artifact_store: Any = None
        self.git_executable = Path("/usr/bin/git")
        try:
            git_details = os.lstat(self.git_executable)
        except OSError as exc:
            raise AcquisitionError(
                "trusted_git_unavailable", "the trusted Git executable is unavailable"
            ) from exc
        if (
            stat.S_ISLNK(git_details.st_mode)
            or not stat.S_ISREG(git_details.st_mode)
            or not os.access(self.git_executable, os.X_OK)
        ):
            raise AcquisitionError(
                "trusted_git_unavailable", "the trusted Git executable is unsafe"
            )
        self.catalog = validate_wikidict_source_catalog(catalog)
        self.state_root = _canonical_root(state_root, create=True)
        self.root = self.state_root / "acquisition"
        self.root.mkdir(mode=0o700, exist_ok=True)
        if self.root.is_symlink() or not self.root.is_dir():
            raise AcquisitionError("unsafe_state", "acquisition state must be a real directory")
        os.chmod(self.root, 0o700)
        for name in ("jobs", "quarantine", "staging", "sources"):
            child = self.root / name
            child.mkdir(mode=0o700, exist_ok=True)
            if child.is_symlink() or not child.is_dir():
                raise AcquisitionError("unsafe_state", "acquisition state components must be real directories")
            os.chmod(child, 0o700)
        self.fixture_root = (
            _canonical_root(fixture_root, create=False) if fixture_root is not None else None
        )
        self.max_object_bytes = _positive(max_object_bytes, "max_object_bytes")
        self.max_total_bytes = _positive(max_total_bytes, "max_total_bytes")
        self.max_objects = _positive(max_objects, "max_objects")
        self.minimum_free_bytes = _positive(
            minimum_free_bytes, "minimum_free_bytes", allow_zero=True
        )
        self.git_command_timeout_seconds = _positive(
            git_command_timeout_seconds, "git_command_timeout_seconds"
        )
        self.git_stream_timeout_seconds = _positive(
            git_stream_timeout_seconds, "git_stream_timeout_seconds"
        )
        self._owns_store = artifact_store is None
        try:
            self._state_descriptor = _open_directory_path(self.state_root)
            self._root_descriptor = _open_directory_at(
                self._state_descriptor, "acquisition"
            )
            for name in ("jobs", "quarantine", "staging", "sources"):
                self._component_descriptors[name] = _open_directory_at(
                    self._root_descriptor, name
                )
            self._managed_identities = {
                "state": self._descriptor_identity(self._state_descriptor),
                "acquisition": self._descriptor_identity(self._root_descriptor),
                **{
                    name: self._descriptor_identity(descriptor)
                    for name, descriptor in self._component_descriptors.items()
                },
            }
            self.artifact_store = artifact_store or ArtifactStore(
                self.state_root, max_artifact_bytes=self.max_object_bytes
            )
            self._validate_managed_tree()
        except Exception:
            self.close()
            raise

    @staticmethod
    def _descriptor_identity(descriptor: int) -> Tuple[int, int]:
        details = os.fstat(descriptor)
        if not stat.S_ISDIR(details.st_mode):
            raise AcquisitionError(
                "unsafe_state", "managed acquisition descriptor is not a directory"
            )
        return int(details.st_dev), int(details.st_ino)

    def _validate_visible_directory(
        self, path: Path, descriptor: int, expected: Tuple[int, int], label: str
    ) -> None:
        try:
            visible = os.lstat(path)
            pinned = os.fstat(descriptor)
        except OSError as exc:
            raise AcquisitionError(
                "managed_state_replaced", "%s acquisition custody is unavailable" % label
            ) from exc
        if (
            stat.S_ISLNK(visible.st_mode)
            or not stat.S_ISDIR(visible.st_mode)
            or not stat.S_ISDIR(pinned.st_mode)
            or (int(visible.st_dev), int(visible.st_ino)) != expected
            or (int(pinned.st_dev), int(pinned.st_ino)) != expected
        ):
            raise AcquisitionError(
                "managed_state_replaced", "%s acquisition custody was replaced" % label
            )

    def _validate_managed_tree(self) -> None:
        if self._state_descriptor < 0 or self._root_descriptor < 0:
            raise AcquisitionError(
                "managed_state_closed", "acquisition custody is closed"
            )
        self._validate_visible_directory(
            self.state_root,
            self._state_descriptor,
            self._managed_identities["state"],
            "state_root",
        )
        self._validate_visible_directory(
            self.root,
            self._root_descriptor,
            self._managed_identities["acquisition"],
            "acquisition",
        )
        try:
            root_entry = os.stat(
                "acquisition", dir_fd=self._state_descriptor, follow_symlinks=False
            )
        except OSError as exc:
            raise AcquisitionError(
                "managed_state_replaced", "acquisition entry was replaced"
            ) from exc
        if (int(root_entry.st_dev), int(root_entry.st_ino)) != self._managed_identities["acquisition"]:
            raise AcquisitionError(
                "managed_state_replaced", "acquisition entry was replaced"
            )
        for name, descriptor in self._component_descriptors.items():
            self._validate_visible_directory(
                self.root / name,
                descriptor,
                self._managed_identities[name],
                name,
            )
            try:
                entry = os.stat(
                    name, dir_fd=self._root_descriptor, follow_symlinks=False
                )
            except OSError as exc:
                raise AcquisitionError(
                    "managed_state_replaced", "%s acquisition entry was replaced" % name
                ) from exc
            if (int(entry.st_dev), int(entry.st_ino)) != self._managed_identities[name]:
                raise AcquisitionError(
                    "managed_state_replaced", "%s acquisition entry was replaced" % name
                )

    def _component_descriptor(self, name: str) -> int:
        self._validate_managed_tree()
        try:
            return self._component_descriptors[name]
        except KeyError as exc:
            raise AcquisitionError(
                "unsafe_state", "unknown acquisition component"
            ) from exc

    def close(self) -> None:
        if self._owns_store and self.artifact_store is not None:
            self.artifact_store.close()
        self.artifact_store = None
        for descriptor in self._component_descriptors.values():
            try:
                os.close(descriptor)
            except OSError:
                pass
        self._component_descriptors = {}
        for name in ("_root_descriptor", "_state_descriptor"):
            descriptor = getattr(self, name, -1)
            if descriptor >= 0:
                try:
                    os.close(descriptor)
                except OSError:
                    pass
                setattr(self, name, -1)

    def __enter__(self) -> "WikidictAcquisitionManager":
        return self

    def __exit__(self, *_args: Any) -> None:
        self.close()

    @contextmanager
    def _lock(self) -> Iterator[None]:
        self._validate_managed_tree()
        flags = (
            os.O_RDWR
            | os.O_CREAT
            | getattr(os, "O_NOFOLLOW", 0)
            | getattr(os, "O_NONBLOCK", 0)
            | getattr(os, "O_CLOEXEC", 0)
        )
        try:
            descriptor = os.open(
                ".acquisition.lock",
                flags,
                0o600,
                dir_fd=self._root_descriptor,
            )
        except OSError as exc:
            raise AcquisitionError("unsafe_state", "acquisition lock is unsafe") from exc
        try:
            details = os.fstat(descriptor)
            if not stat.S_ISREG(details.st_mode) or details.st_nlink != 1:
                raise AcquisitionError("unsafe_state", "acquisition lock must be a single-link regular file")
            os.fchmod(descriptor, 0o600)
            fcntl.flock(descriptor, fcntl.LOCK_EX)
            self._validate_managed_tree()
            yield
        finally:
            os.close(descriptor)

    @staticmethod
    def _logical_catalog_inventory(catalog: Mapping[str, Any]) -> List[Dict[str, Any]]:
        repositories = {row["repository_id"]: row for row in catalog["repositories"]}
        rows: List[Dict[str, Any]] = []
        for repository_id in repositories:
            repository = repositories[repository_id]
            rows.append(
                {
                    "repository_id": repository_id,
                    "git_path": repository["license"]["path"],
                    "source_path": repository_id + "/" + repository["license"]["path"],
                    "role": "license",
                    "git_blob_oid": repository["license"]["git_blob_oid"],
                }
            )
            rows.append(
                {
                    "repository_id": repository_id,
                    "git_path": repository["readme"]["path"],
                    "source_path": repository_id + "/" + repository["readme"]["path"],
                    "role": "readme",
                    "git_blob_oid": repository["readme"]["git_blob_oid"],
                }
            )
        for artifact in catalog["artifacts"]:
            rows.append(
                {
                    "repository_id": artifact["repository_id"],
                    "git_path": artifact["git_path"],
                    "source_path": artifact["repository_id"] + "/" + artifact["git_path"],
                    "role": "data",
                    "artifact_id": artifact["artifact_id"],
                    "git_blob_oid": artifact["git_blob_oid"],
                }
            )
        return sorted(rows, key=lambda row: (row["repository_id"], ROLE_ORDER[row["role"]], row["git_path"]))

    def catalog_plan(self) -> Dict[str, Any]:
        inventory = self._logical_catalog_inventory(self.catalog)
        groups: Dict[str, List[str]] = {}
        for row in inventory:
            groups.setdefault(row["git_blob_oid"], []).append(row["source_path"])
        repositories = [
            {
                "repository_id": repository["repository_id"],
                "url": repository["url"],
                "commit_oid": repository["commit_oid"],
                "tree_oid": repository["tree_oid"],
            }
            for repository in self.catalog["repositories"]
        ]
        deterministic = {
            "schema_version": "hapa.language.wikidict-acquisition-plan.v1",
            "catalog_id": self.catalog["catalog_id"],
            "catalog_version": self.catalog["version"],
            "repositories": repositories,
            "logical_inventory": inventory,
            "unique_objects": [
                {"git_blob_oid": oid, "source_paths": paths}
                for oid, paths in sorted(groups.items())
            ],
        }
        deterministic["plan_digest"] = _sha256_json(deterministic)
        return deterministic

    @staticmethod
    def pinned_dated_dump_spec(project: str, file_kind: str) -> Dict[str, Any]:
        """Return one exact ADR-locked dump record; callers cannot invent facts."""

        if project not in {"enwiki", "itwiki", "jawiki", "zhwiki", "viwiki", "kowiki"}:
            raise AcquisitionError("dump_project_not_allowlisted", "dump project is outside the decision lock")
        if file_kind not in {"page", "page_props", "redirect"}:
            raise AcquisitionError("dump_kind_not_allowlisted", "dump kind is outside the decision lock")
        decision = _read_json_file(
            asset_root("docs") / "adr" / "wikidict-refresh-decision.v1.json",
            maximum=2 * 1024 * 1024,
        )
        artifacts = decision.get("selected_artifacts")
        selected_manifest = decision.get("selected_manifest")
        if (
            decision.get("schema") != "hapa.wikidict-refresh-decision.v1"
            or decision.get("decision_id") != PINNED_DUMP_DECISION_ID
            or decision.get("snapshot_date") != "20260701"
            or not isinstance(artifacts, list)
            or len(artifacts) != 18
            or not isinstance(selected_manifest, Mapping)
            or selected_manifest.get("records_sha256") != PINNED_DUMP_RECORDS_SHA256
            or hashlib.sha256(
                canonical_json(
                    sorted(artifacts, key=lambda row: (row["language"], row["table"]))
                ).encode("utf-8")
            ).hexdigest()
            != PINNED_DUMP_RECORDS_SHA256
        ):
            raise AcquisitionError("dump_decision_lock_invalid", "pinned dump decision lock does not verify")
        matches = [
            row
            for row in artifacts
            if row.get("wiki") == project and row.get("table") == file_kind
        ]
        if len(matches) != 1:
            raise AcquisitionError("dump_decision_lock_invalid", "pinned dump artifact is not unique")
        row = matches[0]
        expected_url = "https://dumps.wikimedia.org/%s/20260701/%s" % (
            project,
            row.get("filename"),
        )
        if (
            row.get("url") != expected_url
            or "/latest/" in expected_url
            or not isinstance(row.get("bytes"), int)
            or row["bytes"] <= 0
            or not isinstance(row.get("official_sha1"), str)
            or re.fullmatch(r"[0-9a-f]{40}", row["official_sha1"]) is None
            or row.get("local_sha256") is not None
        ):
            raise AcquisitionError("dump_decision_lock_invalid", "pinned dump artifact facts are invalid")
        return {
            "decision_id": PINNED_DUMP_DECISION_ID,
            "project": project,
            "dump_date": "20260701",
            "file_kind": file_kind,
            "expected_bytes": row["bytes"],
            "upstream_checksum": {"algorithm": "sha1", "value": row["official_sha1"]},
            "expected_local_sha256": None,
            "source_uri": expected_url,
        }

    def _fixture_manifest(self) -> Dict[str, Any]:
        if self.fixture_root is None:
            raise AcquisitionError("fixture_root_unavailable", "no contained fixture root is configured")
        value = _read_json_file(self.fixture_root / "wikidict-fixture.json")
        required = {"schema_version", "fixture_id", "repositories", "objects", "languages", "manifest_digest"}
        if set(value) != required or value.get("schema_version") != FIXTURE_SCHEMA_VERSION:
            raise AcquisitionError("fixture_manifest_invalid", "fixture manifest uses an unsupported closed contract")
        fixture_id = _safe_id(value["fixture_id"], "fixture_id")
        languages = value["languages"]
        if not isinstance(languages, list) or not languages or not all(
            isinstance(language, str) and re.fullmatch(r"[a-z]{2}", language) for language in languages
        ) or len(languages) != len(set(languages)):
            raise AcquisitionError("fixture_manifest_invalid", "fixture languages must be unique two-letter codes")
        repositories_raw = value["repositories"]
        if not isinstance(repositories_raw, list) or not repositories_raw:
            raise AcquisitionError("fixture_manifest_invalid", "fixture repositories must be non-empty")
        repositories = []
        repository_ids = set()
        for raw in repositories_raw:
            if not isinstance(raw, Mapping) or set(raw) != {"repository_id", "commit_oid", "tree_oid"}:
                raise AcquisitionError("fixture_manifest_invalid", "fixture repository fields are closed")
            repository_id = _safe_id(raw["repository_id"], "repository_id")
            if repository_id in repository_ids:
                raise AcquisitionError("fixture_manifest_invalid", "fixture repository IDs must be unique")
            repository_ids.add(repository_id)
            repositories.append({"repository_id": repository_id, "commit_oid": _oid(raw["commit_oid"], "commit_oid"), "tree_oid": _oid(raw["tree_oid"], "tree_oid")})
        objects_raw = value["objects"]
        if not isinstance(objects_raw, list) or not objects_raw or len(objects_raw) > self.max_objects:
            raise AcquisitionError("object_count_exceeded", "fixture object count is outside its configured ceiling")
        objects = []
        paths = set()
        total = 0
        for raw in objects_raw:
            fields = {"repository_id", "git_path", "role", "git_blob_oid", "expected_sha256", "expected_bytes"}
            if not isinstance(raw, Mapping) or set(raw) != fields:
                raise AcquisitionError("fixture_manifest_invalid", "fixture object fields are closed")
            repository_id = _safe_id(raw["repository_id"], "repository_id")
            if repository_id not in repository_ids:
                raise AcquisitionError("fixture_manifest_invalid", "fixture object references an unknown repository")
            git_path = _safe_git_path(raw["git_path"], "git_path")
            source_path = repository_id + "/" + git_path
            if source_path in paths:
                raise AcquisitionError("fixture_manifest_invalid", "fixture source paths must be unique")
            paths.add(source_path)
            role = raw["role"]
            if role not in ROLE_ORDER:
                raise AcquisitionError("fixture_manifest_invalid", "fixture role is unsupported")
            expected_bytes = _positive(raw["expected_bytes"], "expected_bytes", allow_zero=True)
            if expected_bytes > self.max_object_bytes:
                raise AcquisitionError("oversize", "fixture object exceeds its byte ceiling")
            total += expected_bytes
            objects.append({"repository_id": repository_id, "git_path": git_path, "source_path": source_path, "role": role, "git_blob_oid": _oid(raw["git_blob_oid"], "git_blob_oid"), "expected_sha256": _digest(raw["expected_sha256"], "expected_sha256"), "expected_bytes": expected_bytes})
        if total > self.max_total_bytes:
            raise AcquisitionError("oversize", "fixture closure exceeds its total byte ceiling")
        if not any(row["role"] == "license" for row in objects) or not any(row["role"] == "readme" for row in objects):
            raise AcquisitionError("fixture_manifest_invalid", "fixture closure requires README and LICENSE evidence")
        objects = sorted(objects, key=lambda row: row["source_path"])
        digest_basis = {
            "schema_version": FIXTURE_SCHEMA_VERSION,
            "fixture_id": fixture_id,
            "repositories": repositories,
            "objects": [
                {key: item for key, item in row.items() if key != "source_path"}
                for row in objects
            ],
            "languages": list(languages),
        }
        if value["manifest_digest"] != _sha256_json(digest_basis):
            raise AcquisitionError("fixture_manifest_digest_mismatch", "fixture manifest digest does not verify")
        normalized = dict(digest_basis)
        normalized["objects"] = objects
        normalized["manifest_digest"] = value["manifest_digest"]
        return normalized

    @staticmethod
    def build_fixture_manifest(
        fixture_id: str,
        repositories: Sequence[Mapping[str, Any]],
        objects: Sequence[Mapping[str, Any]],
        languages: Sequence[str],
    ) -> Dict[str, Any]:
        value = {
            "schema_version": FIXTURE_SCHEMA_VERSION,
            "fixture_id": fixture_id,
            "repositories": [dict(row) for row in repositories],
            "objects": sorted([dict(row) for row in objects], key=lambda row: (row["repository_id"], row["git_path"])),
            "languages": list(languages),
        }
        value["manifest_digest"] = _sha256_json(value)
        return value

    def _git(self, repository: Path, arguments: Sequence[str], *, text: bool = True) -> Union[str, bytes]:
        environment = {
            "PATH": "/usr/bin:/bin:/usr/sbin:/sbin",
            "HOME": os.fspath(repository),
            "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_CONFIG_GLOBAL": "/dev/null",
            "GIT_NO_REPLACE_OBJECTS": "1",
            "GIT_TERMINAL_PROMPT": "0",
            "GIT_LFS_SKIP_SMUDGE": "1",
            "LC_ALL": "C",
        }
        try:
            result = subprocess.run(
                [os.fspath(self.git_executable), "-c", "protocol.file.allow=never", "-c", "core.hooksPath=/dev/null", "-C", os.fspath(repository), *arguments],
                env=environment,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                check=False,
                timeout=self.git_command_timeout_seconds,
            )
        except (OSError, subprocess.SubprocessError) as exc:
            raise AcquisitionError("git_command_failed", "bounded Git command failed") from exc
        if result.returncode != 0:
            raise AcquisitionError("git_object_unavailable", "immutable Git object verification failed")
        return result.stdout.decode("ascii").strip() if text else result.stdout

    @staticmethod
    def _verify_git_directory_containment(repository: Path) -> None:
        dot_git = repository / ".git"
        if dot_git.exists() or dot_git.is_symlink():
            details = os.lstat(dot_git)
            if stat.S_ISLNK(details.st_mode) or not stat.S_ISDIR(details.st_mode):
                raise AcquisitionError("git_admin_unsafe", "fixture .git must be a contained real directory")
            git_directory = dot_git
        else:
            head = repository / "HEAD"
            objects = repository / "objects"
            try:
                head_details = os.lstat(head)
                object_details = os.lstat(objects)
            except FileNotFoundError as exc:
                raise AcquisitionError("git_admin_unsafe", "fixture is not a contained Git repository") from exc
            if (
                not stat.S_ISREG(head_details.st_mode)
                or head_details.st_nlink != 1
                or stat.S_ISLNK(object_details.st_mode)
                or not stat.S_ISDIR(object_details.st_mode)
            ):
                raise AcquisitionError("git_admin_unsafe", "bare Git administration files are unsafe")
            git_directory = repository
        resolved = Path(os.path.realpath(git_directory))
        try:
            resolved.relative_to(repository)
        except ValueError as exc:
            raise AcquisitionError("git_admin_unsafe", "Git administration escapes the source root") from exc
        alternates = resolved / "objects" / "info" / "alternates"
        if alternates.exists() or alternates.is_symlink():
            raise AcquisitionError("git_alternates_rejected", "external Git object stores are not accepted")
        config = resolved / "config"
        try:
            config_details = os.lstat(config)
            if not stat.S_ISREG(config_details.st_mode) or config_details.st_nlink != 1:
                raise AcquisitionError(
                    "git_config_unsafe", "Git configuration must be single-link regular custody"
                )
            if config_details.st_size > 1024 * 1024:
                raise AcquisitionError("git_config_unsafe", "Git configuration exceeds its byte ceiling")
            raw_config = config.read_text(encoding="utf-8", errors="strict").lower()
        except FileNotFoundError as exc:
            raise AcquisitionError("git_config_unsafe", "Git configuration is absent") from exc
        except (OSError, UnicodeError) as exc:
            raise AcquisitionError("git_config_unsafe", "Git configuration is unreadable") from exc
        forbidden_config = (
            "[include",
            "[url ",
            "[http",
            "[https",
            "[credential",
            "[submodule",
            "hookspath",
            "sshcommand",
            "gitproxy",
            "fsmonitor",
            "uploadpack",
            "receivepack",
            "proxy =",
            "insteadOf",
        )
        if any(token.lower() in raw_config for token in forbidden_config):
            raise AcquisitionError("git_config_unsafe", "Git configuration contains a forbidden capability")
        count = 0
        for directory, names, files in os.walk(resolved, followlinks=False):
            for name in names:
                count += 1
                details = os.lstat(Path(directory) / name)
                if stat.S_ISLNK(details.st_mode) or not stat.S_ISDIR(details.st_mode):
                    raise AcquisitionError("git_admin_unsafe", "Git administration contains an unsafe directory")
            for name in files:
                count += 1
                details = os.lstat(Path(directory) / name)
                if not stat.S_ISREG(details.st_mode) or details.st_nlink != 1:
                    raise AcquisitionError("hardlink_or_nonregular_rejected", "Git administration files must be single-link regular files")
            if count > DEFAULT_MAX_GIT_ADMIN_FILES:
                raise AcquisitionError("git_admin_oversize", "Git administration file count exceeds its ceiling")

    def _verify_repository(self, repository: Path, commit_oid: str, tree_oid: str) -> None:
        self._verify_git_directory_containment(repository)
        kind = self._git(repository, ["cat-file", "-t", commit_oid])
        if kind != "commit":
            raise AcquisitionError("immutable_object_mismatch", "resolved revision is not the expected commit object")
        observed_tree = self._git(repository, ["rev-parse", commit_oid + "^{tree}"])
        if observed_tree != tree_oid:
            raise AcquisitionError("immutable_object_mismatch", "commit tree differs from the pinned tree object")

    def _disk_preflight(self, additional_bytes: int) -> None:
        try:
            self._validate_managed_tree()
            details = os.fstatvfs(self._root_descriptor)
            free = int(details.f_bavail) * int(details.f_frsize)
        except OSError as exc:
            raise AcquisitionError("disk_preflight_failed", "free disk space could not be measured") from exc
        if free - additional_bytes < self.minimum_free_bytes:
            raise AcquisitionError("disk_reserve_required", "acquisition would breach the configured disk reserve")

    @staticmethod
    def _bounded_tree_bytes(root: Path, ceiling: int) -> int:
        total = 0
        identities = set()
        for directory, names, files in os.walk(root, followlinks=False):
            for name in names:
                details = os.lstat(Path(directory) / name)
                if stat.S_ISLNK(details.st_mode) or not stat.S_ISDIR(details.st_mode):
                    raise AcquisitionError(
                        "managed_source_unsafe",
                        "managed source cache contains an unsafe directory",
                    )
            for name in files:
                details = os.lstat(Path(directory) / name)
                if not stat.S_ISREG(details.st_mode) or details.st_nlink != 1:
                    raise AcquisitionError(
                        "managed_source_unsafe",
                        "managed source cache files must be single-link regular custody",
                    )
                identity = (details.st_dev, details.st_ino)
                if identity in identities:
                    continue
                identities.add(identity)
                total += details.st_size
                if total > ceiling:
                    raise AcquisitionError(
                        "managed_source_oversize",
                        "managed source cache exceeds its byte ceiling",
                    )
        return total

    def _stage_name(self, job_id: str, oid: str) -> str:
        return _safe_id(job_id, "job_id") + "-" + _oid(oid, "git_blob_oid")

    def _stage_blob(
        self,
        repository: Path,
        row: Mapping[str, Any],
        job_id: str,
        receipted: Optional[Mapping[str, Any]],
    ) -> Dict[str, Any]:
        oid = row["git_blob_oid"]
        stage_name = self._stage_name(job_id, oid)
        staging = self._component_descriptor("staging")
        existing = _open_regular_at(staging, stage_name)
        if existing is not None:
            if receipted is None:
                os.close(existing)
                os.unlink(stage_name, dir_fd=staging)
                os.fsync(staging)
            else:
                try:
                    return self._verify_stage_descriptor(
                        existing,
                        {
                            **row,
                            "expected_sha256": receipted["expected_sha256"],
                            "expected_bytes": receipted["expected_bytes"],
                        },
                    )
                finally:
                    os.close(existing)
        elif receipted is not None:
            raise AcquisitionError(
                "receipted_stage_missing",
                "a completed receipted staging object is missing",
            )
        expected_size_text = self._git(repository, ["cat-file", "-s", oid])
        try:
            expected_size = int(expected_size_text)
        except (TypeError, ValueError) as exc:
            raise AcquisitionError("git_object_invalid", "Git object size is invalid") from exc
        if expected_size < 0 or expected_size > self.max_object_bytes:
            raise AcquisitionError("oversize", "Git object exceeds its byte ceiling")
        if "expected_bytes" in row and expected_size != row["expected_bytes"]:
            raise AcquisitionError("partial_or_size_mismatch", "Git object byte length differs from the fixture manifest")
        self._disk_preflight(expected_size)
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
        flags |= getattr(os, "O_CLOEXEC", 0)
        try:
            descriptor = os.open(stage_name, flags, 0o600, dir_fd=staging)
        except OSError as exc:
            raise AcquisitionError("staging_open_failed", "private object staging could not be opened") from exc
        sha1 = hashlib.sha1(("blob %d\0" % expected_size).encode("ascii"))
        sha256 = hashlib.sha256()
        observed = 0
        environment = {
            "PATH": "/usr/bin:/bin:/usr/sbin:/sbin", "HOME": os.fspath(repository),
            "GIT_CONFIG_NOSYSTEM": "1", "GIT_TERMINAL_PROMPT": "0", "GIT_LFS_SKIP_SMUDGE": "1", "LC_ALL": "C",
            "GIT_CONFIG_GLOBAL": "/dev/null",
            "GIT_NO_REPLACE_OBJECTS": "1",
        }
        try:
            process = subprocess.Popen(
                [os.fspath(self.git_executable), "-c", "protocol.file.allow=never", "-c", "core.hooksPath=/dev/null", "-C", os.fspath(repository), "cat-file", "blob", oid],
                env=environment, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            )
        except OSError as exc:
            os.close(descriptor)
            try:
                os.unlink(stage_name, dir_fd=staging)
            except OSError:
                pass
            raise AcquisitionError("git_process_failed", "Git object streamer could not start") from exc
        try:
            assert process.stdout is not None
            deadline = time.monotonic() + self.git_stream_timeout_seconds
            while True:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise AcquisitionError("git_stream_timeout", "Git object stream exceeded its time ceiling")
                ready, _, _ = select.select([process.stdout.fileno()], [], [], min(remaining, 1.0))
                if not ready:
                    continue
                chunk = os.read(process.stdout.fileno(), CHUNK_BYTES)
                if not chunk:
                    break
                observed += len(chunk)
                if observed > expected_size or observed > self.max_object_bytes:
                    raise AcquisitionError("oversize", "Git object exceeded its declared byte length")
                sha1.update(chunk)
                sha256.update(chunk)
                view = memoryview(chunk)
                while view:
                    written = os.write(descriptor, view)
                    if written <= 0:
                        raise AcquisitionError("write_stalled", "object staging made no progress")
                    view = view[written:]
            os.fsync(descriptor)
            try:
                return_code = process.wait(timeout=max(1.0, deadline - time.monotonic()))
            except subprocess.TimeoutExpired as exc:
                raise AcquisitionError("git_stream_timeout", "Git object stream did not terminate") from exc
            if return_code != 0:
                raise AcquisitionError("git_object_unavailable", "Git object streaming failed")
        except Exception:
            process.kill()
            process.wait()
            if process.stdout is not None:
                process.stdout.close()
            if process.stderr is not None:
                process.stderr.close()
            os.close(descriptor)
            try:
                os.unlink(stage_name, dir_fd=staging)
            except OSError:
                pass
            raise
        if process.stdout is not None:
            process.stdout.close()
        if process.stderr is not None:
            process.stderr.close()
        os.close(descriptor)
        result = {"git_blob_oid": oid, "expected_sha256": row.get("expected_sha256", sha256.hexdigest()), "observed_sha256": sha256.hexdigest(), "expected_bytes": row.get("expected_bytes", expected_size), "observed_bytes": observed}
        if observed != expected_size or sha1.hexdigest() != oid:
            try:
                os.unlink(stage_name, dir_fd=staging)
            except FileNotFoundError:
                pass
            raise AcquisitionError("git_blob_checksum_mismatch", "Git blob SHA-1 or byte length does not verify")
        if result["expected_sha256"] != result["observed_sha256"] or result["expected_bytes"] != result["observed_bytes"]:
            try:
                os.unlink(stage_name, dir_fd=staging)
            except FileNotFoundError:
                pass
            raise AcquisitionError("sha256_or_size_mismatch", "expected and observed object custody differ")
        # Pass two reads the staged regular file, sealing expected and observed
        # SHA-256 independently before any vault registration.
        second = self._verify_stage(
            stage_name,
            {**row, "expected_sha256": result["expected_sha256"], "expected_bytes": result["expected_bytes"]},
        )
        return second

    def _verify_stage(self, name: str, row: Mapping[str, Any]) -> Dict[str, Any]:
        descriptor = _open_regular_at(self._component_descriptor("staging"), name)
        if descriptor is None:
            raise AcquisitionError("partial_or_size_mismatch", "staging object is missing")
        try:
            return self._verify_stage_descriptor(descriptor, row)
        finally:
            os.close(descriptor)

    def _verify_stage_descriptor(
        self, descriptor: int, row: Mapping[str, Any]
    ) -> Dict[str, Any]:
        details = os.fstat(descriptor)
        if not stat.S_ISREG(details.st_mode) or details.st_nlink != 1:
            raise AcquisitionError("hardlink_or_nonregular_rejected", "staging objects must be single-link regular files")
        expected_bytes = row.get("expected_bytes", details.st_size)
        if details.st_size != expected_bytes:
            raise AcquisitionError("partial_or_size_mismatch", "staging object is partial")
        os.lseek(descriptor, 0, os.SEEK_SET)
        sha1 = hashlib.sha1(("blob %d\0" % expected_bytes).encode("ascii"))
        sha256 = hashlib.sha256()
        observed = 0
        while True:
            chunk = os.read(descriptor, CHUNK_BYTES)
            if not chunk:
                break
            observed += len(chunk)
            if observed > self.max_object_bytes:
                raise AcquisitionError("oversize", "staging object exceeds its byte ceiling")
            sha1.update(chunk)
            sha256.update(chunk)
        if sha1.hexdigest() != row["git_blob_oid"]:
            raise AcquisitionError("git_blob_checksum_mismatch", "staging object does not match its Git blob identity")
        expected_sha256 = row.get("expected_sha256", sha256.hexdigest())
        if sha256.hexdigest() != expected_sha256 or observed != expected_bytes:
            raise AcquisitionError("sha256_or_size_mismatch", "staging SHA-256 or size does not verify")
        return {"git_blob_oid": row["git_blob_oid"], "expected_sha256": expected_sha256, "observed_sha256": sha256.hexdigest(), "expected_bytes": expected_bytes, "observed_bytes": observed}

    def _job_path(self, job_id: str) -> Path:
        return _descriptor_path(self._component_descriptor("jobs")) / (
            _safe_id(job_id, "job_id") + ".json"
        )

    def _load_job(self, job_id: str) -> Optional[Dict[str, Any]]:
        name = _safe_id(job_id, "job_id") + ".json"
        value = _read_json_at(self._component_descriptor("jobs"), name)
        if value is None:
            return None
        if value.get("receipt_digest") != _receipt_digest(value):
            raise AcquisitionError("receipt_digest_mismatch", "persisted acquisition receipt is corrupt")
        return value

    def _write_job(self, value: Dict[str, Any]) -> Dict[str, Any]:
        value = copy.deepcopy(value)
        value["receipt_digest"] = _receipt_digest(value)
        try:
            _atomic_json_at(
                self._component_descriptor("jobs"),
                _safe_id(value["job_id"], "job_id") + ".json",
                value,
            )
        except (OSError, AcquisitionError) as exc:
            raise AcquisitionError("receipt_write_failed", "acquisition receipt could not be persisted") from exc
        return value

    def _persist_quarantine(self, receipt: Mapping[str, Any]) -> None:
        name = _safe_id(receipt.get("job_id"), "job_id") + ".json"
        directory = self._component_descriptor("quarantine")
        prior = _read_json_at(directory, name)
        if prior is not None:
            if prior != receipt:
                raise AcquisitionError(
                    "quarantine_history_conflict",
                    "terminal quarantine receipt is immutable",
                )
            return
        try:
            _atomic_json_at(directory, name, receipt)
        except (OSError, AcquisitionError) as exc:
            raise AcquisitionError(
                "quarantine_write_failed",
                "quarantine receipt could not be persisted",
            ) from exc

    @staticmethod
    def _snapshot(
        source_id: str,
        repositories: Sequence[Mapping[str, Any]],
        logical: Sequence[Mapping[str, Any]],
        objects: Mapping[str, Mapping[str, Any]],
        languages: Sequence[str],
        scope: str,
        source_manifest_digest: str,
    ) -> Dict[str, Any]:
        inventory = []
        for row in sorted(logical, key=lambda item: item["source_path"]):
            observed = objects[row["git_blob_oid"]]
            inventory.append({"source_path": row["source_path"], "role": row["role"], "git_blob_oid": row["git_blob_oid"], "sha256": observed["observed_sha256"], "bytes": observed["observed_bytes"], **({"artifact_id": row["artifact_id"]} if "artifact_id" in row else {})})
        groups: Dict[str, List[str]] = {}
        for row in inventory:
            groups.setdefault(row["sha256"], []).append(row["source_path"])
        snapshot = {
            "schema_version": SNAPSHOT_SCHEMA_VERSION,
            "source_id": source_id,
            "source_manifest_digest": source_manifest_digest,
            "scope": scope,
            "repositories": [{"repository_id": row["repository_id"], "commit_oid": row["commit_oid"], "tree_oid": row["tree_oid"]} for row in repositories],
            "languages": list(languages),
            "logical_artifact_count": len(inventory),
            "unique_blob_count": len(objects),
            "inventory": inventory,
            "content_groups": [{"sha256": digest, "source_paths": paths} for digest, paths in sorted(groups.items())],
            "truth_boundary": TRUTH_BOUNDARY,
        }
        snapshot["manifest_digest"] = _sha256_json(snapshot)
        snapshot["snapshot_id"] = "wikidict-snapshot-" + snapshot["manifest_digest"]
        return snapshot

    def _artifact_policy(self, snapshot: Mapping[str, Any], source_paths: Sequence[str], oid: str) -> Dict[str, Any]:
        return {
            "source": {"identifier": snapshot["source_id"], "source_paths": list(source_paths), "git_blob_oid": oid},
            "license": {"identifier": "CC0-1.0", "redistributable": True},
            "consent": {"required": False, "granted": False},
            "retention": {"policy": "immutable_dataset_snapshot"},
            "privacy_class": "local_private",
            "export_class": "private_backup",
            "media_type": "text/plain; charset=utf-8",
            "extensions": {
                "dataset_snapshot": {
                    "snapshot_id": snapshot["snapshot_id"],
                    "manifest_digest": snapshot["manifest_digest"],
                    "source_manifest_digest": snapshot["source_manifest_digest"],
                    "closure_status": "candidate_closure",
                }
            },
        }

    def _acquire(
        self,
        source_id: str,
        repositories: Sequence[Mapping[str, Any]],
        logical: Sequence[Mapping[str, Any]],
        repository_root: Path,
        languages: Sequence[str],
        scope: str,
        source_manifest_digest: str,
        *,
        dry_run: bool,
        interrupt_after_objects: Optional[int],
        network_required: bool = False,
        managed_repository_root: bool = False,
    ) -> Dict[str, Any]:
        source_manifest_digest = _digest(
            source_manifest_digest, "source_manifest_digest"
        )
        identity = {"source_id": source_id, "source_manifest_digest": source_manifest_digest, "repositories": [{"repository_id": row["repository_id"], "commit_oid": row["commit_oid"], "tree_oid": row["tree_oid"]} for row in repositories], "logical": list(logical), "languages": list(languages), "scope": scope}
        job_id = "wikidict-" + _sha256_json(identity)[:40]
        if dry_run:
            return {"schema_version": ACQUISITION_SCHEMA_VERSION, "job_id": job_id, "status": "planned", "dry_run": True, "network_required": network_required, "expected": {"logical_artifact_count": len(logical), "unique_blob_count": len({row["git_blob_oid"] for row in logical})}, "writes_performed": False}
        with self._lock():
            existing = self._load_job(job_id)
            if existing is not None and existing.get("status") == "verified":
                offline = self.verify_offline(job_id)
                if not offline["ok"]:
                    raise AcquisitionError("verified_receipt_vault_mismatch", "verified receipt no longer has complete vault custody")
                staging = self._component_descriptor("staging")
                for row in existing.get("observed_objects", []):
                    if isinstance(row, Mapping) and isinstance(row.get("git_blob_oid"), str):
                        try:
                            os.unlink(
                                self._stage_name(job_id, row["git_blob_oid"]),
                                dir_fd=staging,
                            )
                        except FileNotFoundError:
                            pass
                os.fsync(staging)
                return existing
            if existing is not None and existing.get("status") == "quarantined":
                # Quarantine is terminal and immutable for this exact source
                # identity. A corrected source/manifest creates a distinct job;
                # an interrupted staging attempt remains the resumable path.
                self._persist_quarantine(existing)
                return existing
            started_at = existing.get("started_at") if existing is not None else utc_now()
            receipt = existing or {"schema_version": ACQUISITION_SCHEMA_VERSION, "job_id": job_id, "source_id": source_id, "source_manifest_digest": source_manifest_digest, "status": "staging", "started_at": started_at, "acquired_at": None, "network_required": network_required, "scope": scope, "expected": {"logical_artifact_count": len(logical), "unique_blob_count": len({row["git_blob_oid"] for row in logical})}, "observed_objects": [], "snapshot": None, "errors": []}
            receipt = self._write_job(receipt)
            managed_descriptors: List[int] = []
            try:
                repository_paths: Dict[str, Path] = {}
                for repository in repositories:
                    if managed_repository_root:
                        descriptor = _open_directory_at(
                            self._component_descriptor("sources"),
                            _safe_id(repository["repository_id"], "repository_id"),
                        )
                        managed_descriptors.append(descriptor)
                        path = _descriptor_path(descriptor)
                    else:
                        path = _contained_repository(repository_root, Path(repository["repository_id"]))
                    self._verify_repository(path, repository["commit_oid"], repository["tree_oid"])
                    repository_paths[repository["repository_id"]] = path
                by_oid: Dict[str, Dict[str, Any]] = {}
                logical_by_oid: Dict[str, List[Mapping[str, Any]]] = {}
                for row in logical:
                    logical_by_oid.setdefault(row["git_blob_oid"], []).append(row)
                    repository = repository_paths[row["repository_id"]]
                    resolved_blob = self._git(
                        repository,
                        ["rev-parse", next(
                            item["commit_oid"]
                            for item in repositories
                            if item["repository_id"] == row["repository_id"]
                        ) + ":" + row["git_path"]],
                    )
                    if resolved_blob != row["git_blob_oid"]:
                        raise AcquisitionError(
                            "git_path_object_mismatch",
                            "the immutable tree path does not resolve to its declared blob",
                        )
                for oid, rows in logical_by_oid.items():
                    custody_facts = {
                        (row.get("expected_sha256"), row.get("expected_bytes"))
                        for row in rows
                    }
                    if len(custody_facts) != 1:
                        raise AcquisitionError(
                            "duplicate_blob_custody_conflict",
                            "duplicate logical rows disagree on expected SHA-256 or bytes",
                        )
                prior = {row["git_blob_oid"]: row for row in receipt.get("observed_objects", [])}
                declared_sizes: Dict[str, int] = {}
                closure_bytes = 0
                for oid, rows in sorted(logical_by_oid.items()):
                    raw_size = self._git(
                        repository_paths[rows[0]["repository_id"]],
                        ["cat-file", "-s", oid],
                    )
                    try:
                        size = int(raw_size)
                    except (TypeError, ValueError) as exc:
                        raise AcquisitionError(
                            "git_object_invalid", "Git object size is invalid"
                        ) from exc
                    if size < 0 or size > self.max_object_bytes:
                        raise AcquisitionError(
                            "oversize", "Git object exceeds its byte ceiling"
                        )
                    if "expected_bytes" in rows[0] and rows[0]["expected_bytes"] != size:
                        raise AcquisitionError(
                            "partial_or_size_mismatch",
                            "Git object byte length differs from declared custody",
                        )
                    declared_sizes[oid] = size
                    closure_bytes += size
                if closure_bytes > self.max_total_bytes:
                    raise AcquisitionError(
                        "oversize", "acquisition closure exceeds its byte ceiling"
                    )
                remaining_stage_bytes = sum(
                    size for oid, size in declared_sizes.items() if oid not in prior
                )
                # Peak custody includes all new staging bytes plus one full
                # permanent vault closure. Existing staged bytes are already
                # reflected in current free space.
                self._disk_preflight(remaining_stage_bytes + closure_bytes)
                total = 0
                for index, (oid, rows) in enumerate(sorted(logical_by_oid.items())):
                    representative = rows[0]
                    staged = self._stage_blob(
                        repository_paths[representative["repository_id"]],
                        representative,
                        job_id,
                        prior.get(oid),
                    )
                    for other in rows[1:]:
                        # A duplicate OID may span repositories (the five CC0
                        # LICENSE entries). Resolve it independently there too.
                        check = self._git(repository_paths[other["repository_id"]], ["cat-file", "-e", oid])
                        if check != "":
                            raise AcquisitionError("git_object_unavailable", "duplicate Git object could not be resolved")
                    total += staged["observed_bytes"]
                    if total > self.max_total_bytes:
                        raise AcquisitionError("oversize", "acquisition closure exceeds its byte ceiling")
                    observed_row = {key: staged[key] for key in ("git_blob_oid", "expected_sha256", "observed_sha256", "expected_bytes", "observed_bytes")}
                    by_oid[oid] = observed_row
                    prior[oid] = observed_row
                    receipt["observed_objects"] = [prior[key] for key in sorted(prior)]
                    receipt = self._write_job(receipt)
                    if interrupt_after_objects is not None and index + 1 == interrupt_after_objects:
                        raise AcquisitionInterrupted("simulated bounded acquisition interruption")
                snapshot = self._snapshot(
                    source_id,
                    repositories,
                    logical,
                    by_oid,
                    languages,
                    scope,
                    source_manifest_digest,
                )
                # Full closure is now verified. Only this point may register
                # content in the shared artifact vault.
                paths_by_oid = {oid: [row["source_path"] for row in rows] for oid, rows in logical_by_oid.items()}
                for oid in sorted(by_oid):
                    stage_name = self._stage_name(job_id, oid)
                    stage_descriptor = _open_regular_at(
                        self._component_descriptor("staging"), stage_name
                    )
                    if stage_descriptor is None:
                        raise AcquisitionError(
                            "partial_or_size_mismatch",
                            "verified staging object disappeared before publication",
                        )
                    try:
                        record = self.artifact_store.put_verified_descriptor(
                            stage_descriptor,
                            by_oid[oid]["observed_sha256"],
                            by_oid[oid]["observed_bytes"],
                            **self._artifact_policy(snapshot, paths_by_oid[oid], oid),
                        )
                    finally:
                        os.close(stage_descriptor)
                    if record["digest"] != by_oid[oid]["observed_sha256"] or record["byte_length"] != by_oid[oid]["observed_bytes"]:
                        raise AcquisitionError("vault_registration_mismatch", "artifact vault did not preserve verified custody")
                receipt["status"] = "verified"
                receipt["acquired_at"] = utc_now()
                receipt["snapshot"] = snapshot
                receipt["errors"] = []
                receipt = self._write_job(receipt)
                staging = self._component_descriptor("staging")
                for oid in by_oid:
                    try:
                        os.unlink(self._stage_name(job_id, oid), dir_fd=staging)
                    except FileNotFoundError:
                        pass
                os.fsync(staging)
                return receipt
            except AcquisitionInterrupted:
                raise
            except (AcquisitionError, ArtifactError, OSError, subprocess.SubprocessError) as exc:
                if isinstance(exc, AcquisitionError):
                    code = exc.code
                elif isinstance(exc, ArtifactError):
                    code = "artifact_vault_rejected"
                elif isinstance(exc, subprocess.SubprocessError):
                    code = "subprocess_failed"
                else:
                    code = "filesystem_io_failed"
                receipt["status"] = "quarantined"
                receipt["acquired_at"] = utc_now()
                receipt["snapshot"] = None
                receipt["errors"] = [{"code": code, "message": "acquisition failed closed"}]
                receipt = self._write_job(receipt)
                self._persist_quarantine(receipt)
                return receipt
            finally:
                for descriptor in managed_descriptors:
                    try:
                        os.close(descriptor)
                    except OSError:
                        pass

    def acquire_local_fixture(self, *, dry_run: bool = False, interrupt_after_objects: Optional[int] = None) -> Dict[str, Any]:
        manifest = self._fixture_manifest()
        assert self.fixture_root is not None
        return self._acquire(
            "fixture:" + manifest["fixture_id"], manifest["repositories"], manifest["objects"], self.fixture_root / "repositories", manifest["languages"], FIXTURE_SCOPE, manifest["manifest_digest"], dry_run=dry_run, interrupt_after_objects=interrupt_after_objects,
        )

    def acquire_catalog_from_contained_repositories(self, *, dry_run: bool = False, interrupt_after_objects: Optional[int] = None) -> Dict[str, Any]:
        if self.fixture_root is None:
            raise AcquisitionError("fixture_root_unavailable", "no contained source root is configured")
        repositories = [{"repository_id": row["repository_id"], "commit_oid": row["commit_oid"], "tree_oid": row["tree_oid"]} for row in self.catalog["repositories"]]
        return self._acquire(
            self.catalog["catalog_id"] + ":" + self.catalog["version"], repositories, self._logical_catalog_inventory(self.catalog), self.fixture_root / "catalog", CATALOG_LANGUAGES, CATALOG_SCOPE, self.catalog_plan()["plan_digest"], dry_run=dry_run, interrupt_after_objects=interrupt_after_objects,
        )

    def fetch_catalog_sources(self, *, dry_run: bool = False) -> Dict[str, Any]:
        """Fetch only the five exact catalog commits into managed bare repos.

        Git receives catalog constants only. There is no caller URL, ref,
        destination, refspec, protocol, credential, or archive surface.
        ``dry_run`` performs no Git or filesystem source-cache mutation.
        """

        plan = [
            {
                "repository_id": row["repository_id"],
                "source_uri": row["url"],
                "commit_oid": row["commit_oid"],
                "tree_oid": row["tree_oid"],
            }
            for row in self.catalog["repositories"]
        ]
        if dry_run:
            return {
                "schema_version": "hapa.language.wikidict-source-fetch.v1",
                "status": "planned",
                "dry_run": True,
                "network_required": True,
                "repositories": plan,
                "writes_performed": False,
            }
        environment = {
            "PATH": "/usr/bin:/bin:/usr/sbin:/sbin",
            "HOME": os.fspath(_descriptor_path(self._root_descriptor)),
            "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_CONFIG_GLOBAL": "/dev/null",
            "GIT_NO_REPLACE_OBJECTS": "1",
            "GIT_TERMINAL_PROMPT": "0",
            "GIT_LFS_SKIP_SMUDGE": "1",
            "LC_ALL": "C",
        }
        def managed_run(
            arguments: Sequence[str],
            *,
            fetch: bool = False,
            monitor_root: Optional[Path] = None,
        ) -> subprocess.CompletedProcess:
            try:
                if fetch:
                    process = subprocess.Popen(
                        list(arguments),
                        env=environment,
                        stdin=subprocess.DEVNULL,
                        stdout=subprocess.PIPE,
                        stderr=subprocess.PIPE,
                    )
                    deadline = time.monotonic() + 21600
                    while True:
                        try:
                            stdout, stderr = process.communicate(
                                timeout=max(
                                    0.01,
                                    min(1.0, deadline - time.monotonic()),
                                )
                            )
                            return subprocess.CompletedProcess(
                                list(arguments), process.returncode, stdout, stderr
                            )
                        except subprocess.TimeoutExpired:
                            if time.monotonic() >= deadline:
                                process.kill()
                                process.communicate()
                                raise AcquisitionError(
                                    "managed_fetch_failed",
                                    "managed Git fetch exceeded its time ceiling",
                                )
                            if monitor_root is not None:
                                try:
                                    self._bounded_tree_bytes(
                                        monitor_root, self.max_total_bytes
                                    )
                                except Exception:
                                    process.kill()
                                    process.communicate()
                                    raise
                return subprocess.run(
                    list(arguments),
                    env=environment,
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    check=False,
                    timeout=self.git_command_timeout_seconds,
                )
            except (OSError, subprocess.SubprocessError) as exc:
                raise AcquisitionError("managed_fetch_failed", "bounded managed Git command failed") from exc
        completed = []
        with self._lock():
            self._disk_preflight(0)
            sources = self._component_descriptor("sources")
            for row in plan:
                repository_id = _safe_id(row["repository_id"], "repository_id")
                created = False
                try:
                    os.mkdir(repository_id, mode=0o700, dir_fd=sources)
                    created = True
                    os.fsync(sources)
                except FileExistsError:
                    pass
                repository_descriptor = _open_directory_at(sources, repository_id)
                try:
                    repository = _descriptor_path(repository_descriptor)
                    if created:
                        result = managed_run(
                            [os.fspath(self.git_executable), "init", "--bare", "--quiet", os.fspath(repository)],
                        )
                        if result.returncode != 0:
                            raise AcquisitionError("managed_fetch_failed", "managed Git source initialization failed")
                        os.fchmod(repository_descriptor, 0o700)
                    self._verify_git_directory_containment(repository)
                    remote = managed_run(
                        [os.fspath(self.git_executable), "-C", os.fspath(repository), "remote", "get-url", "origin"],
                    )
                    if remote.returncode == 0:
                        if remote.stdout.decode("utf-8", "strict").strip() != row["source_uri"]:
                            raise AcquisitionError("managed_remote_mismatch", "managed source remote differs from the catalog allowlist")
                    else:
                        added = managed_run(
                            [os.fspath(self.git_executable), "-C", os.fspath(repository), "remote", "add", "origin", row["source_uri"]],
                        )
                        if added.returncode != 0:
                            raise AcquisitionError("managed_fetch_failed", "managed catalog remote could not be installed")
                    self._verify_git_directory_containment(repository)
                    source_root = _descriptor_path(sources)
                    cached_bytes = self._bounded_tree_bytes(
                        source_root, self.max_total_bytes
                    )
                    # A fetch may legitimately grow the managed cache all the
                    # way to its configured ceiling. Reserve that remaining
                    # worst case before allowing the network process to start.
                    self._disk_preflight(self.max_total_bytes - cached_bytes)
                    fetched = managed_run(
                        [
                            os.fspath(self.git_executable),
                            "-c", "protocol.file.allow=never",
                            "-c", "protocol.ssh.allow=never",
                            "-c", "protocol.git.allow=never",
                            "-c", "protocol.http.allow=never",
                            "-c", "protocol.https.allow=always",
                            "-c", "http.followRedirects=false",
                            "-C", os.fspath(repository),
                            "fetch", "--quiet", "--no-tags", "--depth=1", "origin", row["commit_oid"],
                        ],
                        fetch=True,
                        monitor_root=source_root,
                    )
                    if fetched.returncode != 0:
                        raise AcquisitionError("managed_fetch_failed", "exact catalog commit fetch failed")
                    self._bounded_tree_bytes(
                        _descriptor_path(sources), self.max_total_bytes
                    )
                    self._verify_repository(repository, row["commit_oid"], row["tree_oid"])
                    completed.append({"repository_id": row["repository_id"], "commit_oid": row["commit_oid"], "tree_oid": row["tree_oid"], "status": "verified_local_git"})
                finally:
                    os.close(repository_descriptor)
        return {
            "schema_version": "hapa.language.wikidict-source-fetch.v1",
            "status": "verified",
            "dry_run": False,
            "network_required": True,
            "repositories": completed,
            "writes_performed": True,
            "fetched_at": utc_now(),
        }

    def acquire_catalog_from_managed_cache(self, *, dry_run: bool = False, interrupt_after_objects: Optional[int] = None, network_required: bool = False) -> Dict[str, Any]:
        repositories = [{"repository_id": row["repository_id"], "commit_oid": row["commit_oid"], "tree_oid": row["tree_oid"]} for row in self.catalog["repositories"]]
        return self._acquire(
            self.catalog["catalog_id"] + ":" + self.catalog["version"],
            repositories,
            self._logical_catalog_inventory(self.catalog),
            _descriptor_path(self._component_descriptor("sources")),
            CATALOG_LANGUAGES,
            CATALOG_SCOPE,
            self.catalog_plan()["plan_digest"],
            dry_run=dry_run,
            interrupt_after_objects=interrupt_after_objects,
            network_required=network_required,
            managed_repository_root=True,
        )

    def fetch_and_acquire_catalog(self, *, dry_run: bool = False, interrupt_after_objects: Optional[int] = None) -> Dict[str, Any]:
        if dry_run:
            self.fetch_catalog_sources(dry_run=True)
            return self.acquire_catalog_from_managed_cache(
                dry_run=True,
                interrupt_after_objects=interrupt_after_objects,
                network_required=True,
            )
        self.fetch_catalog_sources()
        return self.acquire_catalog_from_managed_cache(
            interrupt_after_objects=interrupt_after_objects,
            network_required=True,
        )

    def verify_offline(
        self,
        job_id: str,
        *,
        _expected_receipt_digest: Optional[str] = None,
    ) -> Dict[str, Any]:
        receipt = self._load_job(job_id)
        if (
            _expected_receipt_digest is not None
            and (
                receipt is None
                or receipt.get("receipt_digest") != _expected_receipt_digest
            )
        ):
            return {
                "ok": False,
                "status": "unavailable",
                "job_id": job_id,
                "network_required": False,
                "errors": ["verified_receipt_changed"],
            }
        if receipt is None or receipt.get("status") != "verified" or not isinstance(receipt.get("snapshot"), Mapping):
            return {"ok": False, "status": "unavailable", "job_id": job_id, "network_required": False, "errors": ["verified_receipt_unavailable"]}
        snapshot = receipt["snapshot"]
        manifest = dict(snapshot)
        manifest_digest = manifest.pop("manifest_digest", None)
        manifest.pop("snapshot_id", None)
        errors: List[str] = []
        expected_receipt_fields = {
            "schema_version",
            "job_id",
            "source_id",
            "source_manifest_digest",
            "status",
            "started_at",
            "acquired_at",
            "network_required",
            "scope",
            "expected",
            "observed_objects",
            "snapshot",
            "errors",
            "receipt_digest",
        }
        expected_snapshot_fields = {
            "schema_version",
            "source_id",
            "source_manifest_digest",
            "scope",
            "repositories",
            "languages",
            "logical_artifact_count",
            "unique_blob_count",
            "inventory",
            "content_groups",
            "truth_boundary",
            "manifest_digest",
            "snapshot_id",
        }
        if set(receipt) != expected_receipt_fields:
            errors.append("receipt_contract_mismatch")
        if set(snapshot) != expected_snapshot_fields:
            errors.append("snapshot_contract_mismatch")
        if receipt.get("schema_version") != ACQUISITION_SCHEMA_VERSION:
            errors.append("receipt_schema_mismatch")
        if snapshot.get("schema_version") != SNAPSHOT_SCHEMA_VERSION:
            errors.append("snapshot_schema_mismatch")
        if (
            receipt.get("source_id") != snapshot.get("source_id")
            or receipt.get("scope") != snapshot.get("scope")
            or receipt.get("source_manifest_digest")
            != snapshot.get("source_manifest_digest")
        ):
            errors.append("receipt_snapshot_identity_mismatch")
        if snapshot.get("truth_boundary") != TRUTH_BOUNDARY:
            errors.append("truth_boundary_mismatch")
        source_manifest_digest = snapshot.get("source_manifest_digest")
        if (
            not isinstance(source_manifest_digest, str)
            or DIGEST_RE.fullmatch(source_manifest_digest) is None
        ):
            errors.append("source_manifest_digest_mismatch")
        if manifest_digest != _sha256_json(manifest) or snapshot.get("snapshot_id") != "wikidict-snapshot-" + str(manifest_digest):
            errors.append("snapshot_manifest_digest_mismatch")
        inventory = snapshot.get("inventory")
        if not isinstance(inventory, list):
            inventory = []
            errors.append("snapshot_inventory_invalid")
        if (
            snapshot.get("logical_artifact_count") != len(inventory)
            or receipt.get("expected", {}).get("logical_artifact_count") != len(inventory)
        ):
            errors.append("snapshot_logical_count_mismatch")
        paths = []
        roles: List[str] = []
        by_oid: Dict[str, List[Mapping[str, Any]]] = {}
        content_groups: Dict[str, List[str]] = {}
        for row in inventory:
            if not isinstance(row, Mapping):
                errors.append("snapshot_inventory_invalid")
                continue
            source_path = row.get("source_path")
            digest = row.get("sha256")
            oid = row.get("git_blob_oid")
            if (
                not isinstance(source_path, str)
                or not isinstance(digest, str)
                or DIGEST_RE.fullmatch(digest) is None
                or not isinstance(oid, str)
                or GIT_OID_RE.fullmatch(oid) is None
                or row.get("role") not in ROLE_ORDER
                or isinstance(row.get("bytes"), bool)
                or not isinstance(row.get("bytes"), int)
                or row["bytes"] < 0
            ):
                errors.append("snapshot_inventory_invalid")
                continue
            paths.append(source_path)
            roles.append(row["role"])
            by_oid.setdefault(oid, []).append(row)
            content_groups.setdefault(digest, []).append(source_path)
        if len(paths) != len(set(paths)) or paths != sorted(paths):
            errors.append("snapshot_path_closure_mismatch")
        if (
            snapshot.get("unique_blob_count") != len(by_oid)
            or receipt.get("expected", {}).get("unique_blob_count") != len(by_oid)
        ):
            errors.append("snapshot_unique_count_mismatch")
        if receipt.get("expected") != {
            "logical_artifact_count": len(inventory),
            "unique_blob_count": len(by_oid),
        }:
            errors.append("receipt_expected_closure_mismatch")
        expected_groups = [
            {"sha256": digest, "source_paths": source_paths}
            for digest, source_paths in sorted(content_groups.items())
        ]
        if snapshot.get("content_groups") != expected_groups:
            errors.append("snapshot_content_groups_mismatch")
        expected_logical: Optional[List[Dict[str, Any]]] = None
        if snapshot.get("scope") == CATALOG_SCOPE:
            plan = self.catalog_plan()
            expected_source_id = self.catalog["catalog_id"] + ":" + self.catalog["version"]
            expected_repositories = [
                {
                    "repository_id": row["repository_id"],
                    "commit_oid": row["commit_oid"],
                    "tree_oid": row["tree_oid"],
                }
                for row in self.catalog["repositories"]
            ]
            if (
                snapshot.get("source_id") != expected_source_id
                or snapshot.get("source_manifest_digest") != plan["plan_digest"]
                or snapshot.get("repositories") != expected_repositories
                or snapshot.get("languages") != CATALOG_LANGUAGES
            ):
                errors.append("pinned_catalog_identity_mismatch")
            expected_logical = self._logical_catalog_inventory(self.catalog)
            expected_shapes = {
                row["source_path"]: {
                    "source_path": row["source_path"],
                    "role": row["role"],
                    "git_blob_oid": row["git_blob_oid"],
                    **(
                        {"artifact_id": row["artifact_id"]}
                        if "artifact_id" in row
                        else {}
                    ),
                }
                for row in expected_logical
            }
            actual_shapes = {}
            for row in inventory:
                if isinstance(row, Mapping) and isinstance(row.get("source_path"), str):
                    actual_shapes[row["source_path"]] = {
                        key: value
                        for key, value in row.items()
                        if key not in {"sha256", "bytes"}
                    }
            if actual_shapes != expected_shapes:
                errors.append("pinned_catalog_inventory_mismatch")
            if (
                len(inventory) != 37
                or len(by_oid) != 33
                or roles.count("license") != 5
                or roles.count("readme") != 5
                or roles.count("data") != 27
            ):
                errors.append("pinned_catalog_closure_mismatch")
        elif snapshot.get("scope") == FIXTURE_SCOPE:
            if (
                not isinstance(snapshot.get("source_id"), str)
                or not snapshot["source_id"].startswith("fixture:")
                or not isinstance(snapshot.get("languages"), list)
                or not snapshot["languages"]
                or not all(
                    isinstance(language, str)
                    and re.fullmatch(r"[a-z]{2}", language)
                    for language in snapshot["languages"]
                )
            ):
                errors.append("fixture_identity_mismatch")
            repository_rows = snapshot.get("repositories")
            if not isinstance(repository_rows, list):
                repository_rows = []
                errors.append("fixture_identity_mismatch")
            repository_ids = [
                row.get("repository_id")
                for row in repository_rows
                if isinstance(row, Mapping)
            ]
            fixture_objects = []
            fixture_logical = []
            for row in inventory:
                if not isinstance(row, Mapping):
                    continue
                fixture_source_path = row.get("source_path")
                matches = [
                    repository_id
                    for repository_id in repository_ids
                    if isinstance(repository_id, str)
                    and isinstance(fixture_source_path, str)
                    and fixture_source_path.startswith(repository_id + "/")
                ]
                if len(matches) != 1 or set(row) != {
                    "source_path",
                    "role",
                    "git_blob_oid",
                    "sha256",
                    "bytes",
                }:
                    errors.append("fixture_inventory_mismatch")
                    continue
                repository_id = matches[0]
                git_path = fixture_source_path[len(repository_id) + 1 :]
                fixture_objects.append(
                    {
                        "repository_id": repository_id,
                        "git_path": git_path,
                        "role": row["role"],
                        "git_blob_oid": row["git_blob_oid"],
                        "expected_sha256": row["sha256"],
                        "expected_bytes": row["bytes"],
                    }
                )
                fixture_logical.append(
                    {
                        **fixture_objects[-1],
                        "source_path": row["source_path"],
                    }
                )
            fixture_basis = {
                "schema_version": FIXTURE_SCHEMA_VERSION,
                "fixture_id": str(snapshot.get("source_id", ""))[len("fixture:") :],
                "repositories": repository_rows,
                "objects": sorted(
                    fixture_objects,
                    key=lambda row: (row["repository_id"], row["git_path"]),
                ),
                "languages": snapshot.get("languages"),
            }
            if _sha256_json(fixture_basis) != source_manifest_digest:
                errors.append("fixture_manifest_closure_mismatch")
            expected_logical = fixture_logical
            if roles.count("license") < 1 or roles.count("readme") < 1:
                errors.append("rights_evidence_incomplete")
        else:
            errors.append("snapshot_scope_unsupported")

        if expected_logical is not None:
            expected_identity = {
                "source_id": snapshot.get("source_id"),
                "source_manifest_digest": source_manifest_digest,
                "repositories": snapshot.get("repositories"),
                "logical": expected_logical,
                "languages": snapshot.get("languages"),
                "scope": snapshot.get("scope"),
            }
            expected_job_id = "wikidict-" + _sha256_json(expected_identity)[:40]
            if receipt.get("job_id") != expected_job_id or job_id != expected_job_id:
                errors.append("job_identity_mismatch")

        observed_objects = receipt.get("observed_objects")
        observed_by_oid: Dict[str, Mapping[str, Any]] = {}
        if not isinstance(observed_objects, list):
            errors.append("observed_object_closure_mismatch")
        else:
            for row in observed_objects:
                if (
                    not isinstance(row, Mapping)
                    or set(row)
                    != {
                        "git_blob_oid",
                        "expected_sha256",
                        "observed_sha256",
                        "expected_bytes",
                        "observed_bytes",
                    }
                    or not isinstance(row.get("git_blob_oid"), str)
                    or row["git_blob_oid"] in observed_by_oid
                ):
                    errors.append("observed_object_closure_mismatch")
                    continue
                observed_by_oid[row["git_blob_oid"]] = row
        if (
            set(observed_by_oid) != set(by_oid)
            or not isinstance(observed_objects, list)
            or len(observed_objects) != len(by_oid)
        ):
            errors.append("observed_object_closure_mismatch")

        for oid, rows in sorted(by_oid.items()):
            digest_values = {row["sha256"] for row in rows}
            byte_values = {row["bytes"] for row in rows}
            if len(digest_values) != 1 or len(byte_values) != 1:
                errors.append("logical_blob_binding_mismatch")
                continue
            digest = next(iter(digest_values))
            byte_length = next(iter(byte_values))
            observed = observed_by_oid.get(oid)
            if (
                not isinstance(observed, Mapping)
                or observed.get("expected_sha256") != digest
                or observed.get("observed_sha256") != digest
                or observed.get("expected_bytes") != byte_length
                or observed.get("observed_bytes") != byte_length
            ):
                errors.append("observed_object_binding_mismatch")
            try:
                verification = self.artifact_store.verify(digest)
            except (ArtifactError, TypeError):
                errors.append("vault_artifact_invalid")
                continue
            metadata = verification.get("metadata")
            expected_paths = [row["source_path"] for row in rows]
            source = metadata.get("source") if isinstance(metadata, Mapping) else None
            extensions = metadata.get("extensions") if isinstance(metadata, Mapping) else None
            dataset_snapshot = (
                extensions.get("dataset_snapshot")
                if isinstance(extensions, Mapping)
                else None
            )
            if (
                not verification.get("ok")
                or not isinstance(metadata, Mapping)
                or metadata.get("byte_length") != byte_length
                or not isinstance(source, Mapping)
                or source.get("identifier") != snapshot.get("source_id")
                or source.get("git_blob_oid") != oid
                or source.get("source_paths") != expected_paths
                or not isinstance(dataset_snapshot, Mapping)
                or dataset_snapshot.get("snapshot_id") != snapshot.get("snapshot_id")
                or dataset_snapshot.get("manifest_digest") != manifest_digest
                or dataset_snapshot.get("source_manifest_digest")
                != source_manifest_digest
                or dataset_snapshot.get("closure_status") != "candidate_closure"
            ):
                errors.append("vault_artifact_mismatch")
            try:
                descriptor = self.artifact_store._open_content_descriptor(digest, "raw")
                if descriptor is None:
                    raise ArtifactError("content missing")
                sha1 = hashlib.sha1(("blob %d\0" % byte_length).encode("ascii"))
                sha256 = hashlib.sha256()
                counted = 0
                try:
                    while True:
                        chunk = os.read(descriptor, CHUNK_BYTES)
                        if not chunk:
                            break
                        counted += len(chunk)
                        if counted > byte_length:
                            break
                        sha1.update(chunk)
                        sha256.update(chunk)
                finally:
                    os.close(descriptor)
                if (
                    counted != byte_length
                    or sha1.hexdigest() != oid
                    or sha256.hexdigest() != digest
                ):
                    errors.append("vault_git_blob_mismatch")
            except (ArtifactError, OSError):
                errors.append("vault_git_blob_mismatch")
        return {"ok": not errors, "status": "verified" if not errors else "quarantined", "job_id": job_id, "network_required": False, "snapshot_id": snapshot.get("snapshot_id"), "manifest_digest": manifest_digest, "logical_artifact_count": snapshot.get("logical_artifact_count"), "unique_blob_count": snapshot.get("unique_blob_count"), "errors": sorted(set(errors))}

    def verified_receipt(self, job_id: str) -> Dict[str, Any]:
        """Return a defensive copy only after the complete offline closure verifies."""

        job_id = _safe_id(job_id, "job_id")
        with self._lock():
            receipt = self._load_job(job_id)
            verification = self.verify_offline(
                job_id,
                _expected_receipt_digest=(
                    receipt.get("receipt_digest") if receipt is not None else None
                ),
            )
            verified_receipt = self._load_job(job_id)
            if (
                not verification.get("ok")
                or receipt is None
                or verified_receipt is None
                or receipt != verified_receipt
                or receipt.get("status") != "verified"
                or receipt.get("receipt_digest") != _receipt_digest(receipt)
            ):
                raise AcquisitionError(
                    "verified_receipt_unavailable",
                    "the exact acquisition receipt and artifact closure do not verify offline",
                )
            return copy.deepcopy(receipt)


__all__ = [
    "ACQUISITION_SCHEMA_VERSION",
    "FIXTURE_SCHEMA_VERSION",
    "SNAPSHOT_SCHEMA_VERSION",
    "AcquisitionError",
    "AcquisitionInterrupted",
    "WikidictAcquisitionManager",
]
