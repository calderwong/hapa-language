"""Full-data backup v3 for the local Hapa Language foundation.

The existing :mod:`hapa_language.backup` v2 format remains the small
application-ledger backup.  This module owns a separate, closed full-data
format for the corpus, immutable artifact vault, acquisition receipts,
catalogs, optional projection receipts, and encrypted private annotations.

No caller-supplied arbitrary tree is accepted.  Every source has a fixed
scope, every copied file is single-link regular custody, and the published
bundle is an exact manifest closure.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import sqlite3
import stat
import subprocess
import tempfile
import uuid
from pathlib import Path, PurePosixPath
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple, Union

from .backup import BACKUP_FORMAT, BackupManager
from .constants import asset_root
from .corpus import CORPUS_APPLICATION_ID, CORPUS_DATABASE_NAME, CORPUS_SCHEMA_VERSION, CorpusStore
from .events import canonical_json, utc_now


FULL_DATA_BACKUP_FORMAT = "hapa.language.full-data-backup.v3"
FULL_DATA_MANIFEST = "manifest.json"
FULL_DATA_MANIFEST_DIGEST = "manifest.sha256"
MEMBERS_DIRECTORY = "members"
DEFAULT_RESERVE_BYTES = 8 * 1024 * 1024 * 1024
DEFAULT_MAX_LOGICAL_BYTES = 64 * 1024 * 1024 * 1024
CLONE_METADATA_HEADROOM_BYTES = 64 * 1024 * 1024
CHUNK_BYTES = 1024 * 1024

_DIGEST_RE = re.compile(r"^[0-9a-f]{64}$")
_SAFE_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,159}$")
_SECRET_KEYS = frozenset(
    {
        "access_token",
        "api_key",
        "authorization",
        "bearer_token",
        "bootstrap_secret",
        "cookie",
        "credential",
        "credentials",
        "password",
        "private_key",
        "refresh_token",
        "secret",
        "session",
        "session_id",
        "token",
    }
)
_RECEIPT_SCOPES = ("slice", "current", "diff", "query")
_CORPUS_PLANES: Mapping[str, Tuple[str, ...]] = {
    "snapshot": ("datasets", "dataset_files"),
    "import": ("import_runs", "import_authorities", "file_imports", "source_rows"),
    "qa": (
        "wikidict_qa_runs",
        "wikidict_namespace_quarantines",
        "wikidict_anomaly_facts",
        "wikidict_reciprocal_disagreements",
    ),
    "coverage": ("coverage_projections", "coverage_pairs"),
    "search": ("titles", "title_aliases", "title_observations", "directed_edges", "rejects"),
    "opportunity": ("opportunities",),
    "decision": (
        "opportunity_scores",
        "opportunity_triage_inputs",
        "opportunity_current",
        "projection_metadata",
    ),
}


class FullDataBackupError(RuntimeError):
    """A stable, fail-closed full-data backup error."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


def _reject_duplicate_keys(pairs: List[Tuple[str, Any]]) -> Dict[str, Any]:
    result: Dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise FullDataBackupError("duplicate_json_key", "JSON contains a duplicate key")
        result[key] = value
    return result


def _reject_nonfinite(_value: str) -> None:
    raise FullDataBackupError("nonfinite_json_number", "JSON contains a non-finite number")


def _json_bytes(value: Mapping[str, Any]) -> bytes:
    return (canonical_json(value) + "\n").encode("utf-8")


def _sha256_json(value: Mapping[str, Any]) -> str:
    return hashlib.sha256(canonical_json(value).encode("utf-8")).hexdigest()


def _allocated_bytes(details: os.stat_result) -> int:
    blocks = getattr(details, "st_blocks", None)
    if isinstance(blocks, int) and blocks >= 0:
        return blocks * 512
    return int(details.st_size)


def _open_regular(path: Path) -> Tuple[int, os.stat_result]:
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_CLOEXEC", 0)
    try:
        descriptor = os.open(str(path), flags)
    except OSError as exc:
        raise FullDataBackupError("unsafe_file", "a managed file is unsafe or unavailable") from exc
    details = os.fstat(descriptor)
    if not stat.S_ISREG(details.st_mode) or details.st_nlink != 1:
        os.close(descriptor)
        raise FullDataBackupError(
            "unsafe_file", "managed files must be single-link regular custody"
        )
    if hasattr(os, "geteuid") and details.st_uid != os.geteuid():
        os.close(descriptor)
        raise FullDataBackupError("foreign_file_owner", "a managed file has a foreign owner")
    return descriptor, details


def _hash_descriptor(descriptor: int) -> Tuple[str, int]:
    digest = hashlib.sha256()
    length = 0
    while True:
        chunk = os.read(descriptor, CHUNK_BYTES)
        if not chunk:
            return digest.hexdigest(), length
        digest.update(chunk)
        length += len(chunk)


def _hash_file(path: Path) -> Tuple[str, int, int]:
    descriptor, details = _open_regular(path)
    try:
        digest, length = _hash_descriptor(descriptor)
    finally:
        os.close(descriptor)
    if length != details.st_size:
        raise FullDataBackupError("file_changed", "a managed file changed while it was read")
    return digest, length, _allocated_bytes(details)


def _real_directory(path: Path, *, create: bool = False) -> os.stat_result:
    if create:
        path.mkdir(parents=True, exist_ok=True, mode=0o700)
    try:
        details = path.lstat()
    except FileNotFoundError as exc:
        raise FullDataBackupError("missing_directory", "a required directory is unavailable") from exc
    if stat.S_ISLNK(details.st_mode) or not stat.S_ISDIR(details.st_mode):
        raise FullDataBackupError("unsafe_directory", "managed directories must be real directories")
    if hasattr(os, "geteuid") and details.st_uid != os.geteuid():
        raise FullDataBackupError("foreign_directory_owner", "a managed directory has a foreign owner")
    return details


def _fsync_directory(path: Path) -> None:
    flags = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0)
    descriptor = os.open(str(path), flags)
    try:
        if not stat.S_ISDIR(os.fstat(descriptor).st_mode):
            raise FullDataBackupError("unsafe_directory", "fsync target is not a directory")
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def _safe_logical_path(value: str) -> str:
    if not isinstance(value, str) or not value or "\\" in value or "\x00" in value:
        raise FullDataBackupError("unsafe_member_path", "backup member path is invalid")
    path = PurePosixPath(value)
    if path.is_absolute() or any(part in {"", ".", ".."} for part in path.parts):
        raise FullDataBackupError("unsafe_member_path", "backup member path is not normalized")
    encoded = value.encode("utf-8")
    if len(encoded) > 4096 or any(byte < 0x20 or byte == 0x7F for byte in encoded):
        raise FullDataBackupError("unsafe_member_path", "backup member path is outside its bounds")
    return value


def _safe_name(value: str, field: str) -> str:
    if not isinstance(value, str) or _SAFE_ID_RE.fullmatch(value) is None:
        raise FullDataBackupError("invalid_identifier", "%s is invalid" % field)
    return value


def _inside(path: Path, parent: Path) -> bool:
    try:
        path.resolve(strict=False).relative_to(parent.resolve(strict=False))
        return True
    except ValueError:
        return False


def _walk_regular(root: Path) -> List[Path]:
    root_details = _real_directory(root)
    root_device = root_details.st_dev
    result: List[Path] = []

    def visit(directory: Path) -> None:
        try:
            entries = sorted(os.scandir(directory), key=lambda item: item.name)
        except OSError as exc:
            raise FullDataBackupError("unreadable_directory", "a managed directory is unreadable") from exc
        for entry in entries:
            path = Path(entry.path)
            try:
                details = entry.stat(follow_symlinks=False)
            except OSError as exc:
                raise FullDataBackupError("unsafe_file", "a managed entry is unavailable") from exc
            if details.st_dev != root_device:
                raise FullDataBackupError("mounted_path_rejected", "managed trees cannot cross devices")
            if stat.S_ISLNK(details.st_mode):
                raise FullDataBackupError("symlink_rejected", "managed trees cannot contain symbolic links")
            if stat.S_ISDIR(details.st_mode):
                visit(path)
            elif stat.S_ISREG(details.st_mode) and details.st_nlink == 1:
                if hasattr(os, "geteuid") and details.st_uid != os.geteuid():
                    raise FullDataBackupError("foreign_file_owner", "a managed file has a foreign owner")
                result.append(path)
            elif stat.S_ISREG(details.st_mode):
                raise FullDataBackupError("hardlink_rejected", "managed trees cannot contain hard links")
            else:
                raise FullDataBackupError("special_file_rejected", "managed trees cannot contain special files")

    visit(root)
    return result


def _read_json(path: Path) -> Dict[str, Any]:
    descriptor, _details = _open_regular(path)
    raw = bytearray()
    try:
        while True:
            chunk = os.read(descriptor, CHUNK_BYTES)
            if not chunk:
                break
            raw.extend(chunk)
            if len(raw) > 32 * 1024 * 1024:
                raise FullDataBackupError("json_too_large", "managed JSON exceeds its byte ceiling")
    finally:
        os.close(descriptor)
    try:
        value = json.loads(
            bytes(raw).decode("utf-8"),
            object_pairs_hook=_reject_duplicate_keys,
            parse_constant=_reject_nonfinite,
        )
    except (UnicodeError, json.JSONDecodeError) as exc:
        raise FullDataBackupError("invalid_json", "managed JSON is invalid") from exc
    if not isinstance(value, dict):
        raise FullDataBackupError("invalid_json", "managed JSON must be an object")
    return value


def _assert_no_secret_fields(value: Any) -> None:
    if isinstance(value, Mapping):
        for key, item in value.items():
            normalized = str(key).strip().lower().replace("-", "_")
            if normalized in _SECRET_KEYS:
                raise FullDataBackupError(
                    "secret_field_rejected", "a structured backup source contains a prohibited secret field"
                )
            _assert_no_secret_fields(item)
    elif isinstance(value, list):
        for item in value:
            _assert_no_secret_fields(item)


def _artifact_references(value: Any, *, snapshot_inventory: bool = False) -> Dict[str, set]:
    """Return only explicit content-address fields from a structured receipt.

    Generic ``sha256`` values are not artifact references except inside the
    acquisition snapshot inventory, where that field is the closed contract.
    This prevents unrelated digests from widening backup authority.
    """

    result: Dict[str, set] = {"raw": set(), "derived": set()}

    def visit(item: Any, in_inventory: bool = False) -> None:
        if isinstance(item, Mapping):
            for key, child in item.items():
                if key == "artifact_sha256" and isinstance(child, str) and _DIGEST_RE.fullmatch(child):
                    result["raw"].add(child)
                elif key == "derived_artifact_sha256" and isinstance(child, str) and _DIGEST_RE.fullmatch(child):
                    result["derived"].add(child)
                elif key == "inventory" and isinstance(child, list):
                    for row in child:
                        visit(row, True)
                elif in_inventory and key == "sha256" and isinstance(child, str) and _DIGEST_RE.fullmatch(child):
                    result["raw"].add(child)
                else:
                    visit(child, in_inventory)
        elif isinstance(item, list):
            for child in item:
                visit(child, in_inventory)

    visit(value, snapshot_inventory)
    return result


def _merge_artifact_references(target: Dict[str, set], value: Mapping[str, set]) -> None:
    for artifact_class in ("raw", "derived"):
        target[artifact_class].update(value.get(artifact_class, set()))


def _sql_value(value: Any) -> Any:
    if value is None:
        return ["null", None]
    if isinstance(value, bytes):
        return ["blob", value.hex()]
    if isinstance(value, str):
        return ["text", value]
    if isinstance(value, int):
        return ["integer", str(value)]
    if isinstance(value, float):
        return ["real", value.hex()]
    raise FullDataBackupError("unsupported_sql_value", "corpus contains an unsupported SQLite value")


def _quoted_identifier(value: str) -> str:
    return '"' + value.replace('"', '""') + '"'


def _table_digest(connection: sqlite3.Connection, tables: Sequence[str]) -> Dict[str, Any]:
    digest = hashlib.sha256()
    row_count = 0
    for table in tables:
        info = connection.execute("PRAGMA table_info(%s)" % _quoted_identifier(table)).fetchall()
        if not info:
            raise FullDataBackupError("corpus_schema_incomplete", "a required corpus table is absent")
        columns = [str(row[1]) for row in info]
        primary = [str(row[1]) for row in sorted(info, key=lambda item: int(item[5])) if int(row[5])]
        order = primary or columns
        query = "SELECT %s FROM %s ORDER BY %s" % (
            ",".join(_quoted_identifier(column) for column in columns),
            _quoted_identifier(table),
            ",".join(_quoted_identifier(column) for column in order),
        )
        digest.update((canonical_json({"table": table, "columns": columns}) + "\n").encode("utf-8"))
        for row in connection.execute(query):
            record = [_sql_value(item) for item in row]
            digest.update((canonical_json(record) + "\n").encode("utf-8"))
            row_count += 1
    return {"sha256": digest.hexdigest(), "row_count": row_count, "empty": row_count == 0}


def _corpus_audit(path: Path) -> Dict[str, Any]:
    _hash_file(path)
    try:
        connection = sqlite3.connect(
            path.resolve().as_uri() + "?mode=ro&immutable=1", uri=True
        )
        connection.row_factory = sqlite3.Row
    except sqlite3.Error as exc:
        raise FullDataBackupError("corpus_open_failed", "corpus snapshot is unreadable") from exc
    try:
        integrity = str(connection.execute("PRAGMA integrity_check").fetchone()[0])
        if integrity != "ok":
            raise FullDataBackupError("corpus_integrity_failed", "corpus SQLite integrity failed")
        if connection.execute("PRAGMA foreign_key_check").fetchone() is not None:
            raise FullDataBackupError("corpus_foreign_key_failed", "corpus foreign keys do not verify")
        application_id = int(connection.execute("PRAGMA application_id").fetchone()[0])
        schema_version = int(connection.execute("PRAGMA user_version").fetchone()[0])
        if application_id != CORPUS_APPLICATION_ID:
            raise FullDataBackupError("corpus_application_mismatch", "corpus application identity is invalid")
        if schema_version > CORPUS_SCHEMA_VERSION:
            raise FullDataBackupError("corpus_schema_newer", "corpus schema is newer than this runtime")
        planes = {
            name: _table_digest(connection, tables)
            for name, tables in sorted(_CORPUS_PLANES.items())
        }
        basis = {
            "schema": "hapa.language.full-data-recovery-claims.v1",
            "application_id": application_id,
            "schema_version": schema_version,
            "planes": planes,
        }
        basis["claims_sha256"] = _sha256_json(basis)
        return basis
    except sqlite3.Error as exc:
        raise FullDataBackupError("corpus_audit_failed", "corpus snapshot audit failed") from exc
    finally:
        connection.close()


def _corpus_artifact_digests(path: Path) -> set:
    try:
        connection = sqlite3.connect(
            path.resolve().as_uri() + "?mode=ro&immutable=1", uri=True
        )
    except sqlite3.Error as exc:
        raise FullDataBackupError("corpus_open_failed", "corpus snapshot is unreadable") from exc
    try:
        result = {str(row[0]) for row in connection.execute(
            "SELECT DISTINCT artifact_sha256 FROM dataset_files ORDER BY artifact_sha256"
        )}
    except sqlite3.Error as exc:
        raise FullDataBackupError("corpus_audit_failed", "corpus artifact closure is unreadable") from exc
    finally:
        connection.close()
    if any(_DIGEST_RE.fullmatch(value) is None for value in result):
        raise FullDataBackupError("corpus_artifact_identity_invalid", "corpus artifact identity is invalid")
    return result


def _scope_summary(members: Sequence[Mapping[str, Any]]) -> Dict[str, Dict[str, int]]:
    result: Dict[str, Dict[str, int]] = {}
    for member in members:
        scope = str(member["scope"])
        current = result.setdefault(scope, {"member_count": 0, "logical_bytes": 0, "allocated_bytes": 0})
        current["member_count"] += 1
        current["logical_bytes"] += int(member["byte_length"])
        current["allocated_bytes"] += int(member["allocated_bytes"])
    return {key: result[key] for key in sorted(result)}


def _artifact_audit(member_root: Path) -> Dict[str, Any]:
    objects = 0
    metadata_count = 0
    logical_bytes = 0
    by_class: Dict[str, int] = {"raw": 0, "derived": 0}
    artifacts = member_root / "artifacts"
    if not artifacts.exists():
        return {
            "objects": 0,
            "metadata": 0,
            "logical_bytes": 0,
            "by_class": by_class,
        }
    for artifact_class in ("raw", "derived"):
        metadata_root = artifacts / artifact_class / "metadata"
        if not metadata_root.exists():
            continue
        for metadata_path in _walk_regular(metadata_root):
            metadata = _read_json(metadata_path)
            digest = metadata_path.name[:-5] if metadata_path.name.endswith(".json") else ""
            if (
                _DIGEST_RE.fullmatch(digest) is None
                or metadata_path.parent.name != digest[:2]
                or metadata.get("schema_version") != "hapa.language.artifact.v1"
                or metadata.get("digest") != digest
                or metadata.get("artifact_class") != artifact_class
                or metadata.get("digest_algorithm") != "sha256"
                or metadata.get("artifact_id")
                != "urn:hapa:language:artifact:%s:sha256:%s" % (artifact_class, digest)
            ):
                raise FullDataBackupError("artifact_metadata_invalid", "artifact metadata identity is invalid")
            basis = {key: value for key, value in metadata.items() if key != "record_digest"}
            if metadata.get("record_digest") != _sha256_json(basis):
                raise FullDataBackupError("artifact_metadata_invalid", "artifact metadata digest is invalid")
            export_class = metadata.get("export_class")
            privacy_class = metadata.get("privacy_class")
            if export_class == "never":
                raise FullDataBackupError(
                    "artifact_rights_blocked",
                    "an artifact selected for full-data custody forbids private backup",
                )
            if isinstance(privacy_class, str) and not privacy_class.startswith("public"):
                if export_class != "private_backup":
                    raise FullDataBackupError(
                        "artifact_rights_blocked",
                        "a private artifact lacks private-backup authority",
                    )
            content = artifacts / artifact_class / "sha256" / digest[:2] / digest
            observed_digest, observed_bytes, _ = _hash_file(content)
            if (
                observed_digest != digest
                or metadata.get("byte_length") != observed_bytes
                or metadata.get("availability", {}).get("state") != "available"
            ):
                raise FullDataBackupError("artifact_closure_invalid", "artifact object and metadata do not agree")
            metadata_count += 1
            objects += 1
            logical_bytes += observed_bytes
            by_class[artifact_class] += 1
    return {
        "objects": objects,
        "metadata": metadata_count,
        "logical_bytes": logical_bytes,
        "by_class": by_class,
    }


class FullDataBackupManager:
    """Create, verify, and stage-restore exact full-data v3 bundles."""

    def __init__(
        self,
        state_root: Union[str, Path],
        *,
        catalog_paths: Optional[Mapping[str, Union[str, Path]]] = None,
        receipt_roots: Optional[Mapping[str, Union[str, Path]]] = None,
        private_annotation_root: Optional[Union[str, Path]] = None,
        reserve_bytes: int = DEFAULT_RESERVE_BYTES,
        max_logical_bytes: int = DEFAULT_MAX_LOGICAL_BYTES,
        legacy_manager: Optional[BackupManager] = None,
    ) -> None:
        self.state_root = Path(os.path.abspath(os.fspath(Path(state_root).expanduser())))
        _real_directory(self.state_root)
        if isinstance(reserve_bytes, bool) or not isinstance(reserve_bytes, int) or reserve_bytes < 0:
            raise FullDataBackupError("invalid_reserve", "reserve_bytes must be a nonnegative integer")
        if isinstance(max_logical_bytes, bool) or not isinstance(max_logical_bytes, int) or max_logical_bytes <= 0:
            raise FullDataBackupError("invalid_limit", "max_logical_bytes must be positive")
        self.reserve_bytes = reserve_bytes
        self.max_logical_bytes = max_logical_bytes
        if catalog_paths is None:
            data = asset_root("data")
            catalog_paths = {
                "wikidict-source-catalog": data / "wikidict" / "source-catalog.json",
                "evidence-source-catalog": data / "evidence" / "source-catalog.json",
            }
        self.catalog_paths = {
            _safe_name(name, "catalog name"): Path(path).expanduser().absolute()
            for name, path in catalog_paths.items()
        }
        if set(receipt_roots or {}).difference(_RECEIPT_SCOPES):
            raise FullDataBackupError("invalid_receipt_scope", "receipt roots use a closed scope vocabulary")
        configured_receipts = dict(receipt_roots or {})
        self.receipt_roots = {
            scope: Path(configured_receipts.get(scope, self.state_root / "receipts" / scope)).expanduser().absolute()
            for scope in _RECEIPT_SCOPES
        }
        self.private_annotation_root = Path(
            private_annotation_root
            if private_annotation_root is not None
            else self.state_root / "private-annotations"
        ).expanduser().absolute()
        self.legacy_manager = legacy_manager or BackupManager(self.state_root)

    @staticmethod
    def _add_tree_specs(
        specs: List[Dict[str, Any]], root: Path, logical_prefix: str, scope: str
    ) -> None:
        if not root.exists() and not root.is_symlink():
            return
        for path in _walk_regular(root):
            relative = path.relative_to(root).as_posix()
            logical = _safe_logical_path(logical_prefix + "/" + relative)
            digest, length, allocated = _hash_file(path)
            specs.append(
                {
                    "source_path": path,
                    "path": logical,
                    "scope": scope,
                    "sha256": digest,
                    "byte_length": length,
                    "source_allocated_bytes": allocated,
                    "structured": path.suffix.lower() == ".json",
                }
            )

    @staticmethod
    def _add_one_spec(
        specs: List[Dict[str, Any]],
        source: Path,
        logical: str,
        scope: str,
        *,
        structured: bool,
    ) -> None:
        digest, length, allocated = _hash_file(source)
        specs.append(
            {
                "source_path": source,
                "path": _safe_logical_path(logical),
                "scope": scope,
                "sha256": digest,
                "byte_length": length,
                "source_allocated_bytes": allocated,
                "structured": structured,
            }
        )

    def _source_specs(self, corpus: CorpusStore) -> List[Dict[str, Any]]:
        specs: List[Dict[str, Any]] = []
        references: Dict[str, set] = {"raw": set(), "derived": set()}
        acquisition = self.state_root / "acquisition"
        staging = acquisition / "staging"
        if staging.exists() or staging.is_symlink():
            if _walk_regular(staging):
                raise FullDataBackupError(
                    "acquisition_in_progress",
                    "full-data publication is blocked while resumable acquisition staging is non-empty",
                )
        self._add_tree_specs(specs, acquisition / "jobs", "acquisition/jobs", "acquisition_job_receipt")
        self._add_tree_specs(
            specs,
            acquisition / "quarantine",
            "acquisition/quarantine",
            "acquisition_quarantine_receipt",
        )
        for name, path in sorted(self.catalog_paths.items()):
            if path.suffix.lower() != ".json":
                raise FullDataBackupError("catalog_not_json", "catalog custody must be canonical JSON")
            digest, length, allocated = _hash_file(path)
            value = _read_json(path)
            _assert_no_secret_fields(value)
            specs.append(
                {
                    "source_path": path,
                    "path": _safe_logical_path("resources/catalogs/%s.json" % name),
                    "scope": "source_catalog",
                    "sha256": digest,
                    "byte_length": length,
                    "source_allocated_bytes": allocated,
                    "structured": True,
                }
            )
        for scope, root in sorted(self.receipt_roots.items()):
            self._add_tree_specs(
                specs, root, "receipts/%s" % scope, "%s_receipt" % scope
            )
        # Select content only from closed acquisition/corpus/receipt references.
        # The ArtifactStore is shared with unrelated media and learner content;
        # recursively sweeping it would violate retention and secret boundaries.
        for spec in specs:
            if spec["structured"]:
                value = _read_json(spec["source_path"])
                _assert_no_secret_fields(value)
                _merge_artifact_references(references, _artifact_references(value))
        connection = corpus.connect()
        try:
            for row in connection.execute(
                "SELECT DISTINCT artifact_sha256 FROM dataset_files ORDER BY artifact_sha256"
            ):
                digest = str(row[0])
                if _DIGEST_RE.fullmatch(digest) is None:
                    raise FullDataBackupError(
                        "corpus_artifact_identity_invalid",
                        "corpus dataset file has an invalid artifact identity",
                    )
                references["raw"].add(digest)
        finally:
            connection.close()
        artifacts = self.state_root / "artifacts"
        for artifact_class in ("raw", "derived"):
            for digest in sorted(references[artifact_class]):
                for component in (
                    artifacts,
                    artifacts / artifact_class,
                    artifacts / artifact_class / "sha256",
                    artifacts / artifact_class / "sha256" / digest[:2],
                    artifacts / artifact_class / "metadata",
                    artifacts / artifact_class / "metadata" / digest[:2],
                ):
                    _real_directory(component)
                content = artifacts / artifact_class / "sha256" / digest[:2] / digest
                metadata = (
                    artifacts
                    / artifact_class
                    / "metadata"
                    / digest[:2]
                    / (digest + ".json")
                )
                self._add_one_spec(
                    specs,
                    content,
                    "artifacts/%s/sha256/%s/%s" % (artifact_class, digest[:2], digest),
                    "%s_artifact_object" % artifact_class,
                    structured=False,
                )
                self._add_one_spec(
                    specs,
                    metadata,
                    "artifacts/%s/metadata/%s/%s.json"
                    % (artifact_class, digest[:2], digest),
                    "%s_artifact_metadata" % artifact_class,
                    structured=True,
                )
        if self.private_annotation_root.exists() or self.private_annotation_root.is_symlink():
            files = _walk_regular(self.private_annotation_root)
            if any(path.suffix.lower() not in {".age", ".enc"} for path in files):
                raise FullDataBackupError(
                    "private_annotation_rights_blocked",
                    "private annotation backup is permitted only for encrypted custody",
                )
            self._add_tree_specs(
                specs,
                self.private_annotation_root,
                "private-annotations",
                "encrypted_private_annotation",
            )
        seen: set = set()
        for spec in specs:
            if spec["path"] in seen:
                raise FullDataBackupError("member_collision", "two sources map to one backup member")
            seen.add(spec["path"])
            if spec["structured"]:
                _assert_no_secret_fields(_read_json(spec["source_path"]))
        self._validate_artifact_pairing(specs)
        return sorted(specs, key=lambda item: item["path"])

    @staticmethod
    def _validate_artifact_pairing(specs: Sequence[Mapping[str, Any]]) -> None:
        paths = {str(spec["path"]): spec for spec in specs}
        for spec in specs:
            parts = PurePosixPath(str(spec["path"])).parts
            if len(parts) < 5 or parts[0] != "artifacts":
                continue
            artifact_class, area = parts[1], parts[2]
            name = parts[-1]
            if area == "sha256":
                if _DIGEST_RE.fullmatch(name) is None or name[:2] != parts[-2]:
                    raise FullDataBackupError("artifact_path_invalid", "artifact object path is invalid")
                if spec["sha256"] != name:
                    raise FullDataBackupError("artifact_digest_mismatch", "artifact content identity does not verify")
                metadata = "artifacts/%s/metadata/%s/%s.json" % (artifact_class, name[:2], name)
                if metadata not in paths:
                    raise FullDataBackupError("artifact_metadata_missing", "artifact object metadata is absent")
            elif area == "metadata":
                digest = name[:-5] if name.endswith(".json") else ""
                if _DIGEST_RE.fullmatch(digest) is None or digest[:2] != parts[-2]:
                    raise FullDataBackupError("artifact_path_invalid", "artifact metadata path is invalid")

    @staticmethod
    def _copy_bytes(source: Path, destination: Path, expected_sha256: str, expected_bytes: int) -> Dict[str, Any]:
        destination.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        source_descriptor, source_details = _open_regular(source)
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
        destination_descriptor = -1
        digest = hashlib.sha256()
        length = 0
        try:
            destination_descriptor = os.open(str(destination), flags, 0o600)
            while True:
                chunk = os.read(source_descriptor, CHUNK_BYTES)
                if not chunk:
                    break
                view = memoryview(chunk)
                while view:
                    written = os.write(destination_descriptor, view)
                    if written <= 0:
                        raise FullDataBackupError("copy_stalled", "backup copy made no progress")
                    view = view[written:]
                digest.update(chunk)
                length += len(chunk)
            os.fchmod(destination_descriptor, 0o600)
            os.fsync(destination_descriptor)
        finally:
            os.close(source_descriptor)
            if destination_descriptor >= 0:
                os.close(destination_descriptor)
        current = source.lstat()
        if (
            current.st_dev,
            current.st_ino,
            current.st_size,
            current.st_mtime_ns,
        ) != (
            source_details.st_dev,
            source_details.st_ino,
            source_details.st_size,
            source_details.st_mtime_ns,
        ):
            raise FullDataBackupError("file_changed", "a managed file changed while it was copied")
        if digest.hexdigest() != expected_sha256 or length != expected_bytes:
            raise FullDataBackupError("source_changed", "source bytes changed after inventory")
        copied_digest, copied_length, allocated = _hash_file(destination)
        if copied_digest != expected_sha256 or copied_length != expected_bytes:
            raise FullDataBackupError("copy_verification_failed", "copied bytes do not verify")
        return {"copy_method": "byte_copy", "allocated_bytes": allocated}

    @staticmethod
    def _try_apfs_clone(
        source: Path, destination: Path, expected_sha256: str, expected_bytes: int
    ) -> Optional[Dict[str, Any]]:
        if source.stat().st_dev != destination.parent.stat().st_dev:
            return None
        destination.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        source_before = source.lstat()
        if not stat.S_ISREG(source_before.st_mode) or source_before.st_nlink != 1:
            raise FullDataBackupError("unsafe_file", "clone source is not single-link regular custody")
        try:
            completed = subprocess.run(
                ["/bin/cp", "-c", str(source), str(destination)],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=300,
                check=False,
            )
        except (OSError, subprocess.SubprocessError):
            return None
        if completed.returncode != 0:
            try:
                destination.unlink()
            except FileNotFoundError:
                pass
            return None
        os.chmod(str(destination), 0o600)
        destination_details = destination.lstat()
        source_after = source.lstat()
        if (
            source_before.st_dev,
            source_before.st_ino,
            source_before.st_size,
            source_before.st_mtime_ns,
        ) != (
            source_after.st_dev,
            source_after.st_ino,
            source_after.st_size,
            source_after.st_mtime_ns,
        ):
            raise FullDataBackupError("file_changed", "clone source changed during publication")
        if destination_details.st_ino == source_after.st_ino or destination_details.st_nlink != 1:
            raise FullDataBackupError("hardlink_rejected", "clone publication produced shared link identity")
        digest, length, allocated = _hash_file(destination)
        if digest != expected_sha256 or length != expected_bytes:
            raise FullDataBackupError("clone_verification_failed", "cloned bytes do not verify")
        return {"copy_method": "apfs_clone", "allocated_bytes": allocated}

    @staticmethod
    def _snapshot_corpus_online(source: CorpusStore, destination: Path) -> Dict[str, Any]:
        destination.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        incoming = source.connect()
        target = sqlite3.connect(str(destination))
        try:
            incoming.backup(target)
            target.commit()
            if str(target.execute("PRAGMA integrity_check").fetchone()[0]) != "ok":
                raise FullDataBackupError("corpus_integrity_failed", "SQLite online backup failed integrity")
            target.execute("PRAGMA journal_mode=DELETE")
            target.commit()
        finally:
            target.close()
            incoming.close()
        for suffix in ("-wal", "-shm"):
            try:
                Path(str(destination) + suffix).unlink()
            except FileNotFoundError:
                pass
        os.chmod(str(destination), 0o600)
        descriptor, details = _open_regular(destination)
        try:
            os.fsync(descriptor)
        finally:
            os.close(descriptor)
        return {"copy_method": "sqlite_online_backup", "allocated_bytes": _allocated_bytes(details)}

    @staticmethod
    def _checkpoint_offline_corpus(source: CorpusStore) -> None:
        """Close the WAL cut before cloning an operator-declared offline DB.

        The explicit offline declaration is authority to checkpoint, not proof
        that another process is stopped.  SQLite still supplies the lock and a
        nonzero busy result fails closed.  SHM may remain as rebuildable cache;
        only a nonempty WAL would contain bytes absent from the main image.
        """

        connection = source.connect()
        try:
            row = connection.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()
        finally:
            connection.close()
        if row is None or int(row[0]) != 0:
            raise FullDataBackupError(
                "offline_checkpoint_busy",
                "offline corpus checkpoint could not acquire a complete SQLite cut",
            )
        wal = Path(str(source.path) + "-wal")
        if wal.exists() and wal.lstat().st_size != 0:
            raise FullDataBackupError(
                "offline_checkpoint_incomplete",
                "offline corpus retains committed WAL bytes after checkpoint",
            )

    def _cleanup_stale_stages(self, parent: Path, prefix: str) -> int:
        cleaned = 0
        for candidate in sorted(parent.glob(prefix + "*")):
            details = candidate.lstat()
            if stat.S_ISLNK(details.st_mode) or not stat.S_ISDIR(details.st_mode):
                raise FullDataBackupError("unsafe_staging_entry", "stale staging entry is unsafe")
            shutil.rmtree(str(candidate))
            cleaned += 1
        return cleaned

    def _capacity_receipt(
        self,
        destination_parent: Path,
        source_specs: Sequence[Mapping[str, Any]],
        corpus_estimate: int,
        *,
        clone_eligible: bool,
    ) -> Dict[str, Any]:
        source_logical = sum(int(spec["byte_length"]) for spec in source_specs)
        source_allocated = sum(int(spec["source_allocated_bytes"]) for spec in source_specs)
        logical = source_logical + corpus_estimate
        if logical > self.max_logical_bytes:
            raise FullDataBackupError("backup_limit_exceeded", "full-data logical size exceeds its configured ceiling")
        usage = shutil.disk_usage(destination_parent)
        if clone_eligible:
            working = CLONE_METADATA_HEADROOM_BYTES + max(4096, 4096 * (len(source_specs) + 1))
            basis = "apfs_clone_metadata_headroom_then_recheck_before_fallback"
        else:
            working = logical
            basis = "logical_byte_copy_or_sqlite_snapshot"
        required = self.reserve_bytes + working
        if usage.free < required:
            raise FullDataBackupError("insufficient_free_space", "full-data backup would breach its reserve")
        return {
            "schema": "hapa.language.full-data-capacity-receipt.v1",
            "logical_bytes_estimate": logical,
            "source_allocated_bytes_reported": source_allocated,
            "free_bytes_before": int(usage.free),
            "reserve_bytes": self.reserve_bytes,
            "working_headroom_bytes": working,
            "required_free_bytes": required,
            "accounting_basis": basis,
            "allocated_bytes_are_file_blocks_not_unique_extent_ownership": True,
        }

    def _require_byte_fallback_capacity(self, parent: Path, remaining_bytes: int) -> None:
        if shutil.disk_usage(parent).free < self.reserve_bytes + remaining_bytes:
            raise FullDataBackupError(
                "clone_fallback_capacity_unavailable",
                "APFS clone fallback would breach the configured reserve",
            )

    @staticmethod
    def _acquisition_audit(member_root: Path) -> Dict[str, Any]:
        jobs = member_root / "acquisition" / "jobs"
        quarantine = member_root / "acquisition" / "quarantine"
        verified_jobs = 0
        quarantine_receipts = 0
        logical_objects = 0
        license_members = 0
        readme_members = 0
        if quarantine.exists():
            for path in _walk_regular(quarantine):
                receipt = _read_json(path)
                _assert_no_secret_fields(receipt)
                receipt_digest = receipt.get("receipt_digest")
                basis = {
                    key: value for key, value in receipt.items() if key != "receipt_digest"
                }
                if receipt_digest != _sha256_json(basis):
                    raise FullDataBackupError(
                        "acquisition_receipt_invalid",
                        "quarantine acquisition receipt digest is invalid",
                    )
                quarantine_receipts += 1
        if not jobs.exists():
            return {
                "verified_jobs": 0,
                "quarantine_receipts": quarantine_receipts,
                "logical_objects": 0,
                "license_members": 0,
                "readme_members": 0,
            }
        for path in _walk_regular(jobs):
            receipt = _read_json(path)
            _assert_no_secret_fields(receipt)
            receipt_digest = receipt.get("receipt_digest")
            basis = {key: value for key, value in receipt.items() if key != "receipt_digest"}
            if receipt_digest != _sha256_json(basis):
                raise FullDataBackupError("acquisition_receipt_invalid", "acquisition receipt digest is invalid")
            if receipt.get("status") != "verified":
                continue
            snapshot = receipt.get("snapshot")
            if not isinstance(snapshot, Mapping) or not isinstance(snapshot.get("inventory"), list):
                raise FullDataBackupError("acquisition_receipt_invalid", "verified acquisition snapshot is incomplete")
            snapshot_basis = {
                key: value
                for key, value in snapshot.items()
                if key not in {"manifest_digest", "snapshot_id"}
            }
            manifest_digest = snapshot.get("manifest_digest")
            if manifest_digest != _sha256_json(snapshot_basis):
                raise FullDataBackupError("snapshot_manifest_invalid", "acquisition snapshot digest is invalid")
            if snapshot.get("snapshot_id") != "wikidict-snapshot-" + str(manifest_digest):
                raise FullDataBackupError("snapshot_identity_invalid", "acquisition snapshot identity is invalid")
            verified_jobs += 1
            roles: List[str] = []
            referenced: Dict[str, Dict[str, Any]] = {}
            for item in snapshot["inventory"]:
                if not isinstance(item, Mapping):
                    raise FullDataBackupError("acquisition_receipt_invalid", "snapshot inventory row is invalid")
                digest = item.get("sha256")
                length = item.get("bytes")
                role = item.get("role")
                if not isinstance(digest, str) or _DIGEST_RE.fullmatch(digest) is None:
                    raise FullDataBackupError("acquisition_receipt_invalid", "snapshot object digest is invalid")
                if isinstance(length, bool) or not isinstance(length, int) or length < 0:
                    raise FullDataBackupError("acquisition_receipt_invalid", "snapshot object length is invalid")
                object_path = member_root / "artifacts" / "raw" / "sha256" / digest[:2] / digest
                observed_digest, observed_length, _ = _hash_file(object_path)
                if observed_digest != digest or observed_length != length:
                    raise FullDataBackupError("snapshot_object_missing", "snapshot object closure does not verify")
                roles.append(str(role))
                logical_objects += 1
                group = referenced.setdefault(
                    digest,
                    {"source_paths": set(), "git_blob_oids": set()},
                )
                if not isinstance(item.get("source_path"), str) or not item["source_path"]:
                    raise FullDataBackupError("acquisition_receipt_invalid", "snapshot source path is invalid")
                if not isinstance(item.get("git_blob_oid"), str):
                    raise FullDataBackupError("acquisition_receipt_invalid", "snapshot Git identity is invalid")
                group["source_paths"].add(item["source_path"])
                group["git_blob_oids"].add(item["git_blob_oid"])
            for digest, authority in referenced.items():
                metadata_path = (
                    member_root
                    / "artifacts"
                    / "raw"
                    / "metadata"
                    / digest[:2]
                    / (digest + ".json")
                )
                metadata = _read_json(metadata_path)
                source = metadata.get("source")
                extension = metadata.get("extensions", {}).get("dataset_snapshot", {})
                if (
                    not isinstance(source, Mapping)
                    or source.get("identifier") != receipt.get("source_id", snapshot.get("source_id"))
                    or set(source.get("source_paths", [])) != authority["source_paths"]
                    or source.get("git_blob_oid") not in authority["git_blob_oids"]
                    or len(authority["git_blob_oids"]) != 1
                    or metadata.get("license", {}).get("identifier") != "CC0-1.0"
                    or extension.get("snapshot_id") != snapshot.get("snapshot_id")
                    or extension.get("manifest_digest") != snapshot.get("manifest_digest")
                    or extension.get("source_manifest_digest")
                    != snapshot.get("source_manifest_digest")
                    or extension.get("closure_status") != "candidate_closure"
                ):
                    raise FullDataBackupError(
                        "artifact_lineage_mismatch",
                        "artifact metadata does not match acquisition authority",
                    )
            license_members += roles.count("license")
            readme_members += roles.count("readme")
            if "license" not in roles or "readme" not in roles:
                raise FullDataBackupError("license_readme_missing", "verified snapshot lacks license or README custody")
        return {
            "verified_jobs": verified_jobs,
            "quarantine_receipts": quarantine_receipts,
            "logical_objects": logical_objects,
            "license_members": license_members,
            "readme_members": readme_members,
        }

    def create(
        self,
        destination: Union[str, Path],
        *,
        operation_id: str,
        storage_intent: str = "auto",
        copy_strategy: str = "auto",
        source_offline: bool = False,
    ) -> Dict[str, Any]:
        operation_id = _safe_name(operation_id, "operation_id")
        if storage_intent not in {"auto", "same_device", "independent_storage"}:
            raise FullDataBackupError("invalid_storage_intent", "storage intent is invalid")
        if copy_strategy not in {"auto", "byte_copy", "apfs_clone"}:
            raise FullDataBackupError("invalid_copy_strategy", "copy strategy is invalid")
        destination_path = Path(destination).expanduser().absolute()
        if destination_path.exists() or destination_path.is_symlink():
            verification = self.verify(destination_path)
            if (
                verification.get("ok") is True
                and verification.get("manifest", {}).get("operation_id") == operation_id
            ):
                return {
                    "ok": True,
                    "idempotent": True,
                    "path": str(destination_path),
                    "backup_id": verification["manifest"]["backup_id"],
                    "manifest_digest": verification["manifest_digest"],
                    "storage": verification["manifest"]["storage"],
                }
            raise FullDataBackupError("destination_exists", "backup destination already exists")
        parent = destination_path.parent
        _real_directory(parent, create=True)
        if _inside(destination_path, self.state_root):
            raise FullDataBackupError("destination_inside_state", "full-data backup must be outside live state")
        state_details = _real_directory(self.state_root)
        parent_details = _real_directory(parent)
        same_device = state_details.st_dev == parent_details.st_dev
        if storage_intent == "independent_storage" and same_device:
            raise FullDataBackupError(
                "independent_storage_unproven", "destination is on the same device as live state"
            )
        if same_device:
            storage_truth = "same_device_copy_not_device_loss_protection"
        elif storage_intent == "independent_storage":
            storage_truth = "independent_storage_operator_attested_distinct_device_observed"
        else:
            storage_truth = "distinct_device_observed_independence_not_attested"
        if storage_intent == "same_device" and not same_device:
            raise FullDataBackupError("storage_intent_mismatch", "destination is not on the live-state device")
        clone_eligible = same_device and copy_strategy in {"auto", "apfs_clone"}
        if copy_strategy == "apfs_clone" and not source_offline:
            raise FullDataBackupError(
                "offline_source_required", "APFS corpus cloning requires an explicitly offline source"
            )
        corpus = CorpusStore(self.state_root)
        integrity = corpus.integrity_audit()
        if integrity.get("ok") is not True:
            raise FullDataBackupError("live_corpus_invalid", "live corpus integrity audit failed")
        specs = self._source_specs(corpus)
        corpus_details = corpus.path.lstat()
        corpus_estimate = int(corpus_details.st_size)
        corpus_clone_safe = False
        if source_offline and copy_strategy in {"auto", "apfs_clone"}:
            self._checkpoint_offline_corpus(corpus)
            corpus_clone_safe = True
        for suffix in ("-wal", "-shm"):
            sidecar = Path(str(corpus.path) + suffix)
            if sidecar.exists():
                corpus_estimate += sidecar.lstat().st_size
        capacity = self._capacity_receipt(
            parent,
            specs,
            corpus_estimate,
            clone_eligible=clone_eligible and corpus_clone_safe,
        )
        prefix = ".full-data-stage-%s-" % hashlib.sha256(operation_id.encode("utf-8")).hexdigest()[:16]
        stale_cleaned = self._cleanup_stale_stages(parent, prefix)
        staging = Path(tempfile.mkdtemp(prefix=prefix, dir=str(parent)))
        os.chmod(str(staging), 0o700)
        try:
            member_root = staging / MEMBERS_DIRECTORY
            member_root.mkdir(mode=0o700)
            members: List[Dict[str, Any]] = []
            remaining = sum(int(spec["byte_length"]) for spec in specs) + corpus_estimate
            for spec in specs:
                target = member_root / PurePosixPath(spec["path"])
                target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
                copied: Optional[Dict[str, Any]] = None
                if clone_eligible and copy_strategy in {"auto", "apfs_clone"}:
                    copied = self._try_apfs_clone(
                        spec["source_path"], target, spec["sha256"], spec["byte_length"]
                    )
                    if copied is None and copy_strategy == "apfs_clone":
                        raise FullDataBackupError("apfs_clone_unavailable", "APFS clone publication failed")
                if copied is None:
                    self._require_byte_fallback_capacity(parent, remaining)
                    copied = self._copy_bytes(
                        spec["source_path"], target, spec["sha256"], spec["byte_length"]
                    )
                remaining -= int(spec["byte_length"])
                members.append(
                    {
                        "path": spec["path"],
                        "scope": spec["scope"],
                        "byte_length": spec["byte_length"],
                        "sha256": spec["sha256"],
                        "allocated_bytes": copied["allocated_bytes"],
                        "copy_method": copied["copy_method"],
                    }
                )
            corpus_target = member_root / "corpus" / CORPUS_DATABASE_NAME
            corpus_target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            corpus_copy: Optional[Dict[str, Any]] = None
            if (
                clone_eligible
                and corpus_clone_safe
                and copy_strategy in {"auto", "apfs_clone"}
            ):
                corpus_digest, corpus_length, _ = _hash_file(corpus.path)
                corpus_copy = self._try_apfs_clone(
                    corpus.path, corpus_target, corpus_digest, corpus_length
                )
                if corpus_copy is None and copy_strategy == "apfs_clone":
                    raise FullDataBackupError("apfs_clone_unavailable", "APFS corpus clone failed")
            if corpus_copy is None:
                self._require_byte_fallback_capacity(parent, corpus_estimate)
                corpus_copy = self._snapshot_corpus_online(corpus, corpus_target)
            corpus_digest, corpus_length, corpus_allocated = _hash_file(corpus_target)
            corpus_claims = _corpus_audit(corpus_target)
            selected_raw_digests = {
                PurePosixPath(str(member["path"])).name
                for member in members
                if member["scope"] == "raw_artifact_object"
            }
            corpus_artifacts = _corpus_artifact_digests(corpus_target)
            if not corpus_artifacts.issubset(selected_raw_digests):
                raise FullDataBackupError(
                    "mixed_corpus_artifact_cut",
                    "corpus snapshot references an artifact outside the selected immutable cut",
                )
            members.append(
                {
                    "path": "corpus/%s" % CORPUS_DATABASE_NAME,
                    "scope": "corpus_sqlite_backup_image",
                    "byte_length": corpus_length,
                    "sha256": corpus_digest,
                    "allocated_bytes": corpus_allocated,
                    "copy_method": corpus_copy["copy_method"],
                }
            )
            members.sort(key=lambda item: item["path"])
            artifact_audit = _artifact_audit(member_root)
            acquisition_audit = self._acquisition_audit(member_root)
            methods: Dict[str, int] = {}
            for member in members:
                methods[member["copy_method"]] = methods.get(member["copy_method"], 0) + 1
            manifest = {
                "format": FULL_DATA_BACKUP_FORMAT,
                "backup_id": "urn:hapa:language:full-data-backup:" + str(uuid.uuid4()),
                "operation_id": operation_id,
                "created_at": utc_now(),
                "storage": {
                    "truth": storage_truth,
                    "same_device": same_device,
                    "distinct_device_observed": not same_device,
                    "operator_attested_independent_storage": storage_intent == "independent_storage",
                    "independent_storage": (
                        not same_device and storage_intent == "independent_storage"
                    ),
                    "apfs_clone_is_same_device_cow_not_independent": any(
                        member["copy_method"] == "apfs_clone" for member in members
                    ),
                },
                "capacity": capacity,
                "protection": {
                    "bundle": "owner_selected_local_copy",
                    "private_annotations": (
                        "encrypted_members_only"
                        if any(member["scope"] == "encrypted_private_annotation" for member in members)
                        else "not_present"
                    ),
                    "secrets": "excluded_fail_closed",
                },
                "members": members,
                "scope_summary": _scope_summary(members),
                "copy_summary": {
                    "methods": {key: methods[key] for key in sorted(methods)},
                    "logical_bytes": sum(int(member["byte_length"]) for member in members),
                    "allocated_bytes_reported": sum(int(member["allocated_bytes"]) for member in members),
                    "allocated_bytes_are_file_blocks_not_unique_extent_ownership": True,
                },
                "corpus_recovery_claims": corpus_claims,
                "artifact_closure": artifact_audit,
                "acquisition_closure": acquisition_audit,
                "compatibility": {
                    "lighter_v2_format": BACKUP_FORMAT,
                    "v2_verification_and_restore_unchanged": True,
                    "v2_is_not_full_data": True,
                },
                "excluded": [
                    "bootstrap secrets",
                    "bearer tokens",
                    "identity private keys",
                    "sessions",
                    "mutable acquisition source cache",
                    "in-progress acquisition staging",
                    "unencrypted private annotations",
                ],
            }
            manifest_bytes = _json_bytes(manifest)
            manifest_path = staging / FULL_DATA_MANIFEST
            manifest_path.write_bytes(manifest_bytes)
            os.chmod(str(manifest_path), 0o600)
            digest = hashlib.sha256(manifest_bytes).hexdigest()
            digest_path = staging / FULL_DATA_MANIFEST_DIGEST
            digest_path.write_text(digest + "\n", encoding="ascii")
            os.chmod(str(digest_path), 0o600)
            for path in (manifest_path, digest_path):
                descriptor, _ = _open_regular(path)
                try:
                    os.fsync(descriptor)
                finally:
                    os.close(descriptor)
            _fsync_directory(member_root)
            _fsync_directory(staging)
            verification = self.verify(staging)
            if verification.get("ok") is not True:
                raise FullDataBackupError("staged_verification_failed", "staged full-data bundle does not verify")
            os.replace(str(staging), str(destination_path))
            staging = Path()
            _fsync_directory(parent)
            return {
                "ok": True,
                "idempotent": False,
                "path": str(destination_path),
                "backup_id": manifest["backup_id"],
                "manifest_digest": digest,
                "storage": manifest["storage"],
                "capacity": capacity,
                "copy_summary": manifest["copy_summary"],
                "stale_stages_cleaned": stale_cleaned,
            }
        finally:
            if str(staging) not in {"", "."} and staging.exists():
                shutil.rmtree(str(staging))

    create_backup = create

    def _format(self, bundle: Path) -> Optional[str]:
        manifest = bundle / FULL_DATA_MANIFEST
        try:
            value = _read_json(manifest)
        except FullDataBackupError:
            return None
        result = value.get("format")
        return str(result) if isinstance(result, str) else None

    def verify(self, backup_path: Union[str, Path]) -> Dict[str, Any]:
        bundle = Path(backup_path).expanduser().absolute()
        if bundle.is_symlink() or not bundle.is_dir():
            return {"ok": False, "path": str(bundle), "errors": [{"error": "unsafe_backup_directory"}]}
        if self._format(bundle) == BACKUP_FORMAT:
            result = self.legacy_manager.verify(bundle)
            result["compatibility_mode"] = "legacy_v2"
            return result
        errors: List[Dict[str, Any]] = []
        try:
            top = {entry.name: entry for entry in os.scandir(bundle)}
            if set(top) != {FULL_DATA_MANIFEST, FULL_DATA_MANIFEST_DIGEST, MEMBERS_DIRECTORY}:
                raise FullDataBackupError("bundle_members_inexact", "bundle control members are inexact")
            for entry in top.values():
                details = entry.stat(follow_symlinks=False)
                if entry.name == MEMBERS_DIRECTORY:
                    if stat.S_ISLNK(details.st_mode) or not stat.S_ISDIR(details.st_mode):
                        raise FullDataBackupError("unsafe_members_directory", "member root is unsafe")
                elif not stat.S_ISREG(details.st_mode) or details.st_nlink != 1:
                    raise FullDataBackupError("unsafe_control_member", "bundle control member is unsafe")
            manifest_path = bundle / FULL_DATA_MANIFEST
            digest_path = bundle / FULL_DATA_MANIFEST_DIGEST
            manifest_digest, _, _ = _hash_file(manifest_path)
            expected_digest = digest_path.read_text(encoding="ascii").strip()
            if expected_digest != manifest_digest or _DIGEST_RE.fullmatch(expected_digest) is None:
                raise FullDataBackupError("manifest_digest_mismatch", "manifest digest does not verify")
            manifest = _read_json(manifest_path)
            if manifest.get("format") != FULL_DATA_BACKUP_FORMAT:
                raise FullDataBackupError("unsupported_format", "full-data backup format is unsupported")
            expected_manifest_fields = {
                "format",
                "backup_id",
                "operation_id",
                "created_at",
                "storage",
                "capacity",
                "protection",
                "members",
                "scope_summary",
                "copy_summary",
                "corpus_recovery_claims",
                "artifact_closure",
                "acquisition_closure",
                "compatibility",
                "excluded",
            }
            if set(manifest) != expected_manifest_fields:
                raise FullDataBackupError("manifest_fields_inexact", "manifest fields are not the closed v3 schema")
            if manifest_path.read_bytes() != _json_bytes(manifest):
                raise FullDataBackupError("manifest_not_canonical", "manifest JSON is not canonical")
            if not isinstance(manifest.get("backup_id"), str) or not manifest["backup_id"].startswith(
                "urn:hapa:language:full-data-backup:"
            ):
                raise FullDataBackupError("backup_identity_invalid", "backup identity is invalid")
            _safe_name(manifest.get("operation_id"), "operation_id")
            members = manifest.get("members")
            if not isinstance(members, list) or len(members) > 1_000_000:
                raise FullDataBackupError("member_manifest_invalid", "member manifest is invalid")
            expected: Dict[str, Mapping[str, Any]] = {}
            prior_path = ""
            for member in members:
                if not isinstance(member, Mapping):
                    raise FullDataBackupError("member_manifest_invalid", "member row is invalid")
                if set(member) != {
                    "path",
                    "scope",
                    "byte_length",
                    "sha256",
                    "allocated_bytes",
                    "copy_method",
                }:
                    raise FullDataBackupError("member_manifest_invalid", "member fields are inexact")
                path = _safe_logical_path(member.get("path"))
                if path <= prior_path or path in expected:
                    raise FullDataBackupError("member_order_invalid", "members must be uniquely sorted")
                prior_path = path
                if not isinstance(member.get("scope"), str) or not member["scope"]:
                    raise FullDataBackupError("member_scope_invalid", "member scope is invalid")
                if not isinstance(member.get("byte_length"), int) or isinstance(member.get("byte_length"), bool) or member["byte_length"] < 0:
                    raise FullDataBackupError("member_length_invalid", "member byte length is invalid")
                if not isinstance(member.get("allocated_bytes"), int) or isinstance(member.get("allocated_bytes"), bool) or member["allocated_bytes"] < 0:
                    raise FullDataBackupError("member_allocation_invalid", "member allocation is invalid")
                if not isinstance(member.get("sha256"), str) or _DIGEST_RE.fullmatch(member["sha256"]) is None:
                    raise FullDataBackupError("member_digest_invalid", "member digest is invalid")
                if member.get("copy_method") not in {"byte_copy", "apfs_clone", "sqlite_online_backup"}:
                    raise FullDataBackupError("copy_method_invalid", "member copy method is invalid")
                expected[path] = member
            actual_paths = {
                path.relative_to(bundle / MEMBERS_DIRECTORY).as_posix(): path
                for path in _walk_regular(bundle / MEMBERS_DIRECTORY)
            }
            if set(actual_paths) != set(expected):
                raise FullDataBackupError("member_closure_inexact", "bundle has missing or unexpected member bytes")
            for logical, member in expected.items():
                digest, length, allocated = _hash_file(actual_paths[logical])
                if digest != member["sha256"] or length != member["byte_length"]:
                    raise FullDataBackupError("member_bytes_invalid", "bundle member bytes do not verify")
                if allocated != member["allocated_bytes"]:
                    # Allocated block counts may change after transport or source
                    # deletion.  The value is a creation receipt, not content
                    # identity; it must remain a valid nonnegative claim only.
                    pass
                if member["scope"].endswith("_receipt") or member["scope"] == "source_catalog":
                    _assert_no_secret_fields(_read_json(actual_paths[logical]))
                if member["scope"] == "encrypted_private_annotation" and actual_paths[logical].suffix.lower() not in {".age", ".enc"}:
                    raise FullDataBackupError("private_annotation_unencrypted", "private annotation member is not encrypted custody")
            self._validate_artifact_pairing(members)
            artifact = _artifact_audit(bundle / MEMBERS_DIRECTORY)
            if artifact != manifest.get("artifact_closure"):
                raise FullDataBackupError("artifact_audit_mismatch", "artifact closure claim is stale")
            acquisition = self._acquisition_audit(bundle / MEMBERS_DIRECTORY)
            if acquisition != manifest.get("acquisition_closure"):
                raise FullDataBackupError("acquisition_audit_mismatch", "acquisition closure claim is stale")
            corpus_member = bundle / MEMBERS_DIRECTORY / "corpus" / CORPUS_DATABASE_NAME
            corpus_claims = _corpus_audit(corpus_member)
            if corpus_claims != manifest.get("corpus_recovery_claims"):
                raise FullDataBackupError("corpus_claims_mismatch", "corpus recovery claims do not verify")
            if _scope_summary(members) != manifest.get("scope_summary"):
                raise FullDataBackupError("scope_summary_mismatch", "scope summary is invalid")
            methods: Dict[str, int] = {}
            for member in members:
                method = str(member["copy_method"])
                methods[method] = methods.get(method, 0) + 1
            expected_copy_summary = {
                "methods": {key: methods[key] for key in sorted(methods)},
                "logical_bytes": sum(int(member["byte_length"]) for member in members),
                "allocated_bytes_reported": sum(
                    int(member["allocated_bytes"]) for member in members
                ),
                "allocated_bytes_are_file_blocks_not_unique_extent_ownership": True,
            }
            if manifest.get("copy_summary") != expected_copy_summary:
                raise FullDataBackupError("copy_summary_mismatch", "copy summary is invalid")
            expected_private_protection = (
                "encrypted_members_only"
                if any(member["scope"] == "encrypted_private_annotation" for member in members)
                else "not_present"
            )
            if manifest.get("protection") != {
                "bundle": "owner_selected_local_copy",
                "private_annotations": expected_private_protection,
                "secrets": "excluded_fail_closed",
            }:
                raise FullDataBackupError("protection_claim_invalid", "bundle protection claim is invalid")
            capacity = manifest.get("capacity")
            capacity_fields = {
                "schema",
                "logical_bytes_estimate",
                "source_allocated_bytes_reported",
                "free_bytes_before",
                "reserve_bytes",
                "working_headroom_bytes",
                "required_free_bytes",
                "accounting_basis",
                "allocated_bytes_are_file_blocks_not_unique_extent_ownership",
            }
            if not isinstance(capacity, Mapping) or set(capacity) != capacity_fields:
                raise FullDataBackupError("capacity_claim_invalid", "capacity receipt fields are invalid")
            for field in (
                "logical_bytes_estimate",
                "source_allocated_bytes_reported",
                "free_bytes_before",
                "reserve_bytes",
                "working_headroom_bytes",
                "required_free_bytes",
            ):
                if isinstance(capacity.get(field), bool) or not isinstance(capacity.get(field), int) or capacity[field] < 0:
                    raise FullDataBackupError("capacity_claim_invalid", "capacity receipt value is invalid")
            if (
                capacity.get("schema") != "hapa.language.full-data-capacity-receipt.v1"
                or capacity.get("required_free_bytes")
                != capacity.get("reserve_bytes") + capacity.get("working_headroom_bytes")
                or capacity.get("free_bytes_before") < capacity.get("required_free_bytes")
                or capacity.get("allocated_bytes_are_file_blocks_not_unique_extent_ownership") is not True
                or capacity.get("accounting_basis")
                not in {
                    "apfs_clone_metadata_headroom_then_recheck_before_fallback",
                    "logical_byte_copy_or_sqlite_snapshot",
                }
            ):
                raise FullDataBackupError("capacity_claim_invalid", "capacity receipt is internally inconsistent")
            if manifest.get("compatibility") != {
                "lighter_v2_format": BACKUP_FORMAT,
                "v2_verification_and_restore_unchanged": True,
                "v2_is_not_full_data": True,
            }:
                raise FullDataBackupError("compatibility_claim_invalid", "v2 compatibility claim is invalid")
            if manifest.get("excluded") != [
                "bootstrap secrets",
                "bearer tokens",
                "identity private keys",
                "sessions",
                "mutable acquisition source cache",
                "in-progress acquisition staging",
                "unencrypted private annotations",
            ]:
                raise FullDataBackupError("exclusion_claim_invalid", "backup exclusions are invalid")
            storage = manifest.get("storage")
            if not isinstance(storage, Mapping):
                raise FullDataBackupError("storage_truth_invalid", "storage truth is absent")
            if set(storage) != {
                "truth",
                "same_device",
                "distinct_device_observed",
                "operator_attested_independent_storage",
                "independent_storage",
                "apfs_clone_is_same_device_cow_not_independent",
            }:
                raise FullDataBackupError("storage_truth_invalid", "storage truth fields are inexact")
            if storage.get("truth") not in {
                "same_device_copy_not_device_loss_protection",
                "independent_storage_operator_attested_distinct_device_observed",
                "distinct_device_observed_independence_not_attested",
            }:
                raise FullDataBackupError("storage_truth_invalid", "storage truth label is invalid")
            if storage.get("truth") == "same_device_copy_not_device_loss_protection" and (
                storage.get("same_device") is not True
                or storage.get("distinct_device_observed") is not False
                or storage.get("independent_storage") is not False
            ):
                raise FullDataBackupError("storage_truth_invalid", "same-device truth facts conflict")
            if storage.get("truth") == "independent_storage_operator_attested_distinct_device_observed" and (
                storage.get("same_device") is not False
                or storage.get("distinct_device_observed") is not True
                or storage.get("operator_attested_independent_storage") is not True
                or storage.get("independent_storage") is not True
            ):
                raise FullDataBackupError("storage_truth_invalid", "independent-storage truth facts conflict")
            if storage.get("truth") == "distinct_device_observed_independence_not_attested" and (
                storage.get("same_device") is not False
                or storage.get("distinct_device_observed") is not True
                or storage.get("operator_attested_independent_storage") is not False
                or storage.get("independent_storage") is not False
            ):
                raise FullDataBackupError("storage_truth_invalid", "distinct-device truth facts conflict")
            has_clone = any(member["copy_method"] == "apfs_clone" for member in members)
            if has_clone and (
                storage.get("same_device") is not True
                or storage.get("independent_storage") is not False
                or storage.get("distinct_device_observed") is not False
                or storage.get("apfs_clone_is_same_device_cow_not_independent") is not True
            ):
                raise FullDataBackupError("clone_truth_invalid", "APFS clone storage truth is invalid")
            return {
                "ok": True,
                "path": str(bundle),
                "manifest_digest": manifest_digest,
                "manifest": manifest,
                "corpus_recovery_claims": corpus_claims,
                "errors": [],
            }
        except (OSError, UnicodeError, FullDataBackupError) as exc:
            code = exc.code if isinstance(exc, FullDataBackupError) else "backup_unreadable"
            errors.append({"error": code})
            return {"ok": False, "path": str(bundle), "errors": errors}

    verify_backup = verify

    @staticmethod
    def _copy_verified_member(source: Path, destination: Path, member: Mapping[str, Any]) -> None:
        FullDataBackupManager._copy_bytes(
            source, destination, str(member["sha256"]), int(member["byte_length"])
        )

    def restore(
        self,
        backup_path: Union[str, Path],
        target_root: Optional[Union[str, Path]] = None,
        *,
        offline: bool,
        replace: bool = False,
    ) -> Dict[str, Any]:
        bundle = Path(backup_path).expanduser().absolute()
        if self._format(bundle) == BACKUP_FORMAT:
            selected = self.state_root if target_root is None else Path(target_root).expanduser().absolute()
            if selected != self.state_root:
                raise FullDataBackupError("legacy_target_unsupported", "v2 restore targets its configured state root")
            if not offline:
                raise FullDataBackupError("offline_restore_required", "restore requires explicit offline custody")
            result = self.legacy_manager.restore(bundle)
            result["compatibility_mode"] = "legacy_v2"
            return result
        if not offline:
            raise FullDataBackupError("offline_restore_required", "full-data restore requires explicit offline custody")
        verification = self.verify(bundle)
        if verification.get("ok") is not True:
            raise FullDataBackupError("backup_verification_failed", "full-data backup verification failed")
        target = (
            self.state_root
            if target_root is None
            else Path(target_root).expanduser().absolute()
        )
        parent = target.parent
        _real_directory(parent, create=True)
        if _inside(bundle, target) or _inside(target, bundle):
            raise FullDataBackupError("restore_path_overlap", "backup and restore paths cannot overlap")
        if target.exists() or target.is_symlink():
            if target.is_symlink() or not target.is_dir():
                raise FullDataBackupError("unsafe_restore_target", "restore target is unsafe")
            if not replace:
                raise FullDataBackupError("restore_target_exists", "restore target exists and replace is false")
        restore_logical_bytes = sum(
            int(member["byte_length"])
            for member in verification["manifest"]["members"]
        )
        if shutil.disk_usage(parent).free < self.reserve_bytes + restore_logical_bytes:
            raise FullDataBackupError(
                "insufficient_restore_space",
                "staged restore would breach the configured disk reserve",
            )
        operation = str(uuid.uuid4())
        stage = parent / (".full-data-restore-stage-" + operation)
        displaced = parent / (".full-data-restore-displaced-" + operation)
        stage.mkdir(mode=0o700)
        installed = False
        displaced_present = False
        manifest = verification["manifest"]
        try:
            for member in manifest["members"]:
                source = bundle / MEMBERS_DIRECTORY / PurePosixPath(member["path"])
                destination = stage / PurePosixPath(member["path"])
                self._copy_verified_member(source, destination, member)
            staged_corpus = stage / "corpus" / CORPUS_DATABASE_NAME
            staged_claims = _corpus_audit(staged_corpus)
            if staged_claims != manifest["corpus_recovery_claims"]:
                raise FullDataBackupError("staged_restore_claims_mismatch", "staged corpus claims do not verify")
            restored_paths = {
                path.relative_to(stage).as_posix(): path for path in _walk_regular(stage)
            }
            expected_paths = {member["path"] for member in manifest["members"]}
            if set(restored_paths) != expected_paths:
                raise FullDataBackupError("staged_restore_inexact", "staged restore is not an exact closure")
            if target.exists():
                os.replace(str(target), str(displaced))
                displaced_present = True
            try:
                os.replace(str(stage), str(target))
                installed = True
                _fsync_directory(parent)
            except Exception:
                if displaced_present and not target.exists():
                    os.replace(str(displaced), str(target))
                    displaced_present = False
                raise
            if displaced_present:
                shutil.rmtree(str(displaced))
                displaced_present = False
                _fsync_directory(parent)
            final_claims = _corpus_audit(target / "corpus" / CORPUS_DATABASE_NAME)
            if final_claims != manifest["corpus_recovery_claims"]:
                raise FullDataBackupError("installed_restore_claims_mismatch", "installed corpus claims do not verify")
            return {
                "ok": True,
                "path": str(target),
                "backup_id": manifest["backup_id"],
                "manifest_digest": verification["manifest_digest"],
                "offline": True,
                "replaced": replace,
                "member_count": len(manifest["members"]),
                "corpus_recovery_claims": final_claims,
                "empty_planes": [
                    name
                    for name, value in sorted(final_claims["planes"].items())
                    if value["empty"]
                ],
            }
        finally:
            if not installed and stage.exists():
                shutil.rmtree(str(stage))
            if displaced_present and displaced.exists() and not target.exists():
                os.replace(str(displaced), str(target))


__all__ = [
    "FULL_DATA_BACKUP_FORMAT",
    "FullDataBackupError",
    "FullDataBackupManager",
]
