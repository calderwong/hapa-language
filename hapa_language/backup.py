"""Verified backup and recovery for the partitioned SQLite ledgers.

Bundles are deliberately simple directories containing the private and public
database snapshots, a canonical manifest, and a digest of that manifest.  They
are plaintext owner-selected backups; no encryption claim is made here.
"""

import hashlib
import json
import os
import shutil
import sqlite3
import stat
import tempfile
import uuid
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Tuple, Union

from .events import GENESIS_DIGEST, canonical_json, utc_now, validate_event
from .storage import (
    APPLICATION_ID,
    DATABASE_FILENAMES,
    PARTITIONS,
    STORAGE_SCHEMA_VERSION,
    Storage,
    validate_partition_policy,
)


BACKUP_FORMAT = "hapa.language.backup.v1"
MANIFEST_NAME = "manifest.json"
MANIFEST_DIGEST_NAME = "manifest.sha256"


class BackupError(RuntimeError):
    """Raised when a backup cannot be created, verified, or restored safely."""


def _reject_duplicate_keys(pairs: List[Tuple[str, Any]]) -> Dict[str, Any]:
    value: Dict[str, Any] = {}
    for key, item in pairs:
        if key in value:
            raise BackupError("backup manifest contains duplicate keys")
        value[key] = item
    return value


def _reject_nonfinite(_value: str) -> None:
    raise BackupError("backup manifest contains a non-finite number")


def _sha256_file(path: Path) -> Tuple[str, int]:
    if path.is_symlink():
        raise BackupError("backup paths cannot be symbolic links")
    flags = os.O_RDONLY
    if hasattr(os, "O_NOFOLLOW"):
        flags |= os.O_NOFOLLOW
    descriptor = os.open(str(path), flags)
    digest = hashlib.sha256()
    size = 0
    try:
        details = os.fstat(descriptor)
        if not stat.S_ISREG(details.st_mode):
            raise BackupError("backup member must be a regular file")
        while True:
            chunk = os.read(descriptor, 1024 * 1024)
            if not chunk:
                break
            digest.update(chunk)
            size += len(chunk)
    finally:
        os.close(descriptor)
    return digest.hexdigest(), size


def _private_directory(path: Path) -> None:
    path.mkdir(parents=True, exist_ok=True, mode=0o700)
    details = path.lstat()
    if stat.S_ISLNK(details.st_mode) or not stat.S_ISDIR(details.st_mode):
        raise BackupError("backup path must be a real directory")
    os.chmod(str(path), 0o700)


def _owner_destination_parent(path: Path) -> None:
    """Prepare an owner-selected parent without changing existing permissions."""

    if path.exists() or path.is_symlink():
        details = path.lstat()
        if stat.S_ISLNK(details.st_mode) or not stat.S_ISDIR(details.st_mode):
            raise BackupError("backup destination parent must be a real directory")
        return
    _private_directory(path)


def _atomic_write(path: Path, value: bytes) -> None:
    _private_directory(path.parent)
    descriptor, temporary = tempfile.mkstemp(prefix=".write-", dir=str(path.parent))
    try:
        os.fchmod(descriptor, 0o600)
        offset = 0
        while offset < len(value):
            offset += os.write(descriptor, value[offset:])
        os.fsync(descriptor)
        os.close(descriptor)
        descriptor = -1
        os.replace(temporary, str(path))
    finally:
        if descriptor >= 0:
            os.close(descriptor)
        try:
            os.unlink(temporary)
        except FileNotFoundError:
            pass


def _copy_regular(source: Path, destination: Path) -> None:
    if source.is_symlink() or not source.is_file():
        raise BackupError("backup database member is not a regular file")
    _private_directory(destination.parent)
    descriptor, temporary = tempfile.mkstemp(prefix=".copy-", dir=str(destination.parent))
    os.close(descriptor)
    try:
        with source.open("rb") as incoming, open(temporary, "wb") as outgoing:
            shutil.copyfileobj(incoming, outgoing, length=1024 * 1024)
            outgoing.flush()
            os.fsync(outgoing.fileno())
        os.chmod(temporary, 0o600)
        os.replace(temporary, str(destination))
    finally:
        try:
            os.unlink(temporary)
        except FileNotFoundError:
            pass


def _inside(path: Path, parent: Path) -> bool:
    try:
        path.resolve().relative_to(parent.resolve())
        return True
    except ValueError:
        return False


def _database_audit(
    path: Path,
    partition: str,
    *,
    verifier: Optional[Any],
    require_public_signatures: bool,
) -> Dict[str, Any]:
    errors: List[Dict[str, Any]] = []
    if path.is_symlink() or not path.is_file():
        return {
            "ok": False,
            "partition": partition,
            "events_checked": 0,
            "errors": [{"error": "database_member_missing_or_unsafe"}],
        }
    try:
        connection = sqlite3.connect(
            path.resolve().as_uri() + "?mode=ro&immutable=1", uri=True
        )
        connection.row_factory = sqlite3.Row
    except sqlite3.Error as exc:
        return {
            "ok": False,
            "partition": partition,
            "events_checked": 0,
            "errors": [{"error": "database_open_failed", "detail": str(exc)}],
        }
    checked = 0
    event_ids: List[str] = []
    try:
        integrity = connection.execute("PRAGMA integrity_check").fetchone()[0]
        if integrity != "ok":
            errors.append({"error": "sqlite_integrity_failed", "detail": integrity})
        application_id = int(connection.execute("PRAGMA application_id").fetchone()[0])
        user_version = int(connection.execute("PRAGMA user_version").fetchone()[0])
        if application_id != APPLICATION_ID:
            errors.append({"error": "unexpected_application_id"})
        if user_version > STORAGE_SCHEMA_VERSION:
            errors.append({"error": "database_schema_is_newer_than_runtime"})
        rows = connection.execute(
            """
            SELECT event_id, digest, feed_id, feed_sequence, previous_digest,
                   payload_digest, privacy_class, export_class, envelope_json
            FROM events ORDER BY feed_id, feed_sequence
            """
        ).fetchall()
        grouped: Dict[str, List[sqlite3.Row]] = {}
        for row in rows:
            grouped.setdefault(str(row["feed_id"]), []).append(row)
        for feed_id, feed_rows in sorted(grouped.items()):
            previous = GENESIS_DIGEST
            for expected_sequence, row in enumerate(feed_rows):
                checked += 1
                try:
                    event = json.loads(
                        row["envelope_json"],
                        object_pairs_hook=_reject_duplicate_keys,
                        parse_constant=_reject_nonfinite,
                    )
                except (TypeError, json.JSONDecodeError, BackupError):
                    errors.append({"feed_id": feed_id, "error": "invalid_event_json"})
                    continue
                event_ids.append(str(event.get("event_id")))
                mismatches = [
                    name
                    for name in (
                        "event_id",
                        "digest",
                        "feed_id",
                        "feed_sequence",
                        "previous_digest",
                        "payload_digest",
                        "privacy_class",
                        "export_class",
                    )
                    if event.get(name) != row[name]
                ]
                if mismatches:
                    errors.append(
                        {
                            "event_id": event.get("event_id"),
                            "error": "event_column_mismatch",
                            "fields": mismatches,
                        }
                    )
                validation = validate_event(
                    event,
                    expected_previous_digest=previous,
                    expected_sequence=expected_sequence,
                    verifier=verifier,
                    require_signature=(
                        partition == "public" and require_public_signatures
                    ),
                )
                policy = validate_partition_policy(partition, event)
                validation_errors = list(validation.errors) + list(policy)
                if validation_errors:
                    errors.append(
                        {
                            "event_id": event.get("event_id"),
                            "error": "event_chain_or_policy_invalid",
                            "details": sorted(set(validation_errors)),
                        }
                    )
                previous = str(event.get("digest"))
        return {
            "ok": not errors,
            "partition": partition,
            "events_checked": checked,
            "application_id": application_id,
            "schema_version": user_version,
            "event_ids": event_ids,
            "signature_verification": (
                "performed"
                if partition != "public" or require_public_signatures
                else "not_performed"
            ),
            "errors": errors,
        }
    except sqlite3.Error as exc:
        errors.append({"error": "database_query_failed", "detail": str(exc)})
        return {
            "ok": False,
            "partition": partition,
            "events_checked": checked,
            "event_ids": event_ids,
            "errors": errors,
        }
    finally:
        connection.close()


class BackupManager:
    """Create verified database snapshots and restore them with rollback custody."""

    def __init__(
        self, state_root: Union[str, Path, Storage], *, verifier: Optional[Any] = None
    ) -> None:
        if isinstance(state_root, Storage):
            self.storage = state_root
            self.state_root = state_root.state_root
        else:
            self.state_root = Path(state_root).expanduser().resolve()
            self.storage = Storage(self.state_root)
        self.verifier = verifier
        self.backup_root = self.state_root / "backups"

    @staticmethod
    def _validate_destination_path(destination_path: Path, database_root: Path) -> None:
        if destination_path.exists() or destination_path.is_symlink():
            raise BackupError("backup destination must not already exist")
        if _inside(destination_path, database_root):
            raise BackupError("backup destination cannot be inside the live database directory")
        ancestor = destination_path.parent
        while not ancestor.exists() and not ancestor.is_symlink():
            parent = ancestor.parent
            if parent == ancestor:
                break
            ancestor = parent
        if ancestor.is_symlink():
            raise BackupError("backup destination ancestor cannot be a symbolic link")
        if not ancestor.is_dir():
            raise BackupError("backup destination ancestor must be a directory")

    def validate_destination(
        self, destination: Optional[Union[str, Path]] = None
    ) -> Dict[str, Any]:
        """Validate structural create eligibility without changing the filesystem."""

        if self.backup_root.exists() or self.backup_root.is_symlink():
            details = self.backup_root.lstat()
            if stat.S_ISLNK(details.st_mode) or not stat.S_ISDIR(details.st_mode):
                raise BackupError("backup root must be a real directory")
        if destination is None:
            destination_path = self.backup_root / "backup-dry-run-reservation"
        else:
            selected = Path(destination).expanduser().absolute()
            if selected.is_symlink():
                raise BackupError("backup destination cannot be a symbolic link")
            destination_path = selected.resolve(strict=False)
        self._validate_destination_path(destination_path, self.storage.database_root)
        return {
            "ok": True,
            "eligible": True,
            "destination": None if destination is None else str(destination_path),
        }

    def _snapshot(self, partition: str, destination: Path) -> None:
        source = self.storage.connect(partition)
        target = sqlite3.connect(str(destination))
        try:
            source.backup(target)
            target.commit()
            if target.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
                raise BackupError("SQLite snapshot integrity check failed")
            target.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        finally:
            target.close()
            source.close()
        for suffix in ("-wal", "-shm"):
            sidecar = Path(str(destination) + suffix)
            try:
                sidecar.unlink()
            except FileNotFoundError:
                pass
        os.chmod(str(destination), 0o600)

    def create(
        self,
        destination: Optional[Union[str, Path]] = None,
        *,
        operation_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        self.validate_destination(destination)
        _private_directory(self.backup_root)
        backup_id = "urn:hapa:language:backup:" + str(uuid.uuid4())
        if destination is None:
            destination_path = self.backup_root / ("backup-" + backup_id.rsplit(":", 1)[-1])
        else:
            selected = Path(destination).expanduser().absolute()
            if selected.is_symlink():
                raise BackupError("backup destination cannot be a symbolic link")
            destination_path = selected.resolve(strict=False)
        self._validate_destination_path(destination_path, self.storage.database_root)
        _owner_destination_parent(destination_path.parent)
        staging: Optional[Path] = Path(
            tempfile.mkdtemp(prefix=".backup-stage-", dir=str(destination_path.parent))
        )
        try:
            databases: Dict[str, Dict[str, Any]] = {}
            audits: Dict[str, Dict[str, Any]] = {}
            for partition in sorted(PARTITIONS):
                filename = DATABASE_FILENAMES[partition]
                snapshot = staging / filename
                self._snapshot(partition, snapshot)
                digest, size = _sha256_file(snapshot)
                databases[partition] = {
                    "path": filename,
                    "sha256": digest,
                    "byte_length": size,
                }
                audits[partition] = _database_audit(
                    snapshot,
                    partition,
                    verifier=self.verifier,
                    require_public_signatures=self.verifier is not None,
                )
                audits[partition].pop("event_ids", None)
            manifest = {
                "format": BACKUP_FORMAT,
                "backup_id": backup_id,
                "created_at": utc_now(),
                "protection": "plaintext-owner-selected-copy",
                "contains_private_data": True,
                "scope": ["private", "public"],
                "databases": databases,
                "chain_audit": audits,
                "excluded_by_default": [
                    "bearer tokens",
                    "bootstrap secrets",
                    "identity private keys",
                    "sessions",
                    "artifact bytes",
                ],
            }
            if operation_id is not None:
                if not isinstance(operation_id, str) or not operation_id:
                    raise BackupError("backup operation identity is invalid")
                manifest["operation_id"] = operation_id
            manifest_bytes = (canonical_json(manifest) + "\n").encode("utf-8")
            _atomic_write(staging / MANIFEST_NAME, manifest_bytes)
            manifest_digest = hashlib.sha256(manifest_bytes).hexdigest()
            _atomic_write(staging / MANIFEST_DIGEST_NAME, (manifest_digest + "\n").encode("ascii"))
            os.replace(str(staging), str(destination_path))
            staging = None
            result = {
                "ok": True,
                "backup_id": backup_id,
                "created_at": manifest["created_at"],
                "path": str(destination_path),
                "manifest_digest": manifest_digest,
                "contains_private_data": True,
                "protection": "plaintext-owner-selected-copy",
                "databases": databases,
            }
            if operation_id is not None:
                result["operation_id"] = operation_id
            return result
        finally:
            if staging is not None and staging.exists():
                shutil.rmtree(str(staging))

    create_backup = create

    def verify(
        self,
        backup_path: Union[str, Path],
        *,
        verifier: Optional[Any] = None,
        require_public_signatures: bool = True,
    ) -> Dict[str, Any]:
        bundle = Path(backup_path).expanduser().absolute()
        errors: List[Dict[str, Any]] = []
        if bundle.is_symlink() or not bundle.is_dir():
            return {"ok": False, "path": str(bundle), "errors": [{"error": "unsafe_backup_directory"}]}
        expected_members = {
            DATABASE_FILENAMES["private"],
            DATABASE_FILENAMES["public"],
            MANIFEST_NAME,
            MANIFEST_DIGEST_NAME,
        }
        try:
            actual_members = {item.name for item in bundle.iterdir()}
        except OSError:
            return {
                "ok": False,
                "path": str(bundle),
                "errors": [{"error": "backup_members_unreadable"}],
            }
        if actual_members != expected_members:
            return {
                "ok": False,
                "path": str(bundle),
                "errors": [
                    {
                        "error": "backup_members_inexact",
                        "missing_count": len(expected_members.difference(actual_members)),
                        "unexpected_count": len(actual_members.difference(expected_members)),
                    }
                ],
            }
        manifest_path = bundle / MANIFEST_NAME
        digest_path = bundle / MANIFEST_DIGEST_NAME
        try:
            actual_manifest_digest, _ = _sha256_file(manifest_path)
            if digest_path.is_symlink():
                raise BackupError("manifest digest cannot be a symbolic link")
            digest_bytes = digest_path.read_bytes()
            expected_manifest_digest = digest_bytes.decode("ascii").strip()
            if expected_manifest_digest != actual_manifest_digest:
                errors.append({"error": "manifest_digest_mismatch"})
            manifest = json.loads(
                manifest_path.read_text(encoding="utf-8"),
                object_pairs_hook=_reject_duplicate_keys,
                parse_constant=_reject_nonfinite,
            )
        except (OSError, UnicodeError, json.JSONDecodeError, BackupError) as exc:
            return {
                "ok": False,
                "path": str(bundle),
                "errors": [{"error": "manifest_unreadable", "detail": str(exc)}],
            }
        if not isinstance(manifest, Mapping):
            return {
                "ok": False,
                "path": str(bundle),
                "errors": [{"error": "manifest_invalid"}],
            }
        if manifest.get("format") != BACKUP_FORMAT:
            errors.append({"error": "unsupported_backup_format"})
        if manifest.get("scope") != ["private", "public"]:
            errors.append({"error": "partition_scope_incomplete"})
        if manifest.get("protection") != "plaintext-owner-selected-copy":
            errors.append({"error": "backup_protection_claim_is_not_supported"})
        if manifest.get("contains_private_data") is not True:
            errors.append({"error": "backup_private_data_flag_invalid"})
        audits: Dict[str, Dict[str, Any]] = {}
        all_event_ids: Dict[str, set] = {}
        database_entries = manifest.get("databases")
        if not isinstance(database_entries, Mapping):
            errors.append({"error": "database_manifest_missing"})
            database_entries = {}
        selected_verifier = verifier if verifier is not None else self.verifier
        for partition in sorted(PARTITIONS):
            entry = database_entries.get(partition)
            expected_name = DATABASE_FILENAMES[partition]
            if not isinstance(entry, Mapping) or entry.get("path") != expected_name:
                errors.append({"partition": partition, "error": "database_manifest_invalid"})
                continue
            member = bundle / expected_name
            try:
                digest, size = _sha256_file(member)
                if digest != entry.get("sha256"):
                    errors.append({"partition": partition, "error": "database_digest_mismatch"})
                if size != entry.get("byte_length"):
                    errors.append({"partition": partition, "error": "database_length_mismatch"})
            except (OSError, BackupError) as exc:
                errors.append({"partition": partition, "error": "database_member_unreadable", "detail": str(exc)})
                continue
            audit = _database_audit(
                member,
                partition,
                verifier=selected_verifier,
                require_public_signatures=require_public_signatures,
            )
            all_event_ids[partition] = set(audit.pop("event_ids", []))
            audits[partition] = audit
            if not audit["ok"]:
                errors.append({"partition": partition, "error": "database_chain_invalid", "details": audit["errors"]})
        overlap = all_event_ids.get("private", set()).intersection(all_event_ids.get("public", set()))
        if overlap:
            errors.append({"error": "event_identity_crosses_privacy_partition", "event_ids": sorted(overlap)})
        return {
            "ok": not errors,
            "path": str(bundle),
            "backup_id": manifest.get("backup_id"),
            "manifest_digest": actual_manifest_digest,
            "manifest": manifest,
            "chain_audit": audits,
            "errors": errors,
        }

    verify_backup = verify

    def restore(
        self,
        backup_path: Union[str, Path],
        *,
        verifier: Optional[Any] = None,
        rollback_destination: Optional[Union[str, Path]] = None,
    ) -> Dict[str, Any]:
        selected_verifier = verifier if verifier is not None else self.verifier
        verification = self.verify(
            backup_path,
            verifier=selected_verifier,
            require_public_signatures=True,
        )
        if not verification["ok"]:
            raise BackupError("backup verification failed: " + canonical_json(verification["errors"]))
        bundle = Path(backup_path).expanduser().absolute()
        if _inside(bundle, self.storage.database_root):
            raise BackupError("backup source cannot be inside the live database directory")
        rollback = self.create(rollback_destination)
        stage_root = Path(tempfile.mkdtemp(prefix=".restore-stage-", dir=str(self.state_root)))
        migration_audit: Dict[str, Dict[str, Any]] = {}
        try:
            stage_database = stage_root / "database"
            _private_directory(stage_database)
            before_versions: Dict[str, int] = {}
            for partition in sorted(PARTITIONS):
                filename = DATABASE_FILENAMES[partition]
                destination = stage_database / filename
                _copy_regular(bundle / filename, destination)
                connection = sqlite3.connect(str(destination))
                try:
                    before_versions[partition] = int(connection.execute("PRAGMA user_version").fetchone()[0])
                finally:
                    connection.close()
            staged_store = Storage(stage_root)
            for partition in sorted(PARTITIONS):
                chain = staged_store.verify_chains(partition, verifier=selected_verifier)
                if not chain["ok"]:
                    raise BackupError("staged database chain failed after migration")
                first = staged_store.rebuild_projections(partition)
                second = staged_store.rebuild_projections(partition)
                deterministic = first.projection_digest == second.projection_digest
                if not deterministic:
                    raise BackupError("projection rebuild is not deterministic")
                connection = staged_store.connect(partition)
                try:
                    connection.execute("PRAGMA wal_checkpoint(TRUNCATE)")
                    after_version = int(connection.execute("PRAGMA user_version").fetchone()[0])
                    integrity = connection.execute("PRAGMA integrity_check").fetchone()[0]
                finally:
                    connection.close()
                if integrity != "ok":
                    raise BackupError("staged database integrity failed after migration")
                migration_audit[partition] = {
                    "schema_version_before": before_versions[partition],
                    "schema_version_after": after_version,
                    "events_replayed": second.event_count,
                    "projection_count": second.projection_count,
                    "projection_digest": second.projection_digest,
                    "deterministic": deterministic,
                }

            database_root = self.storage.database_root
            if database_root.is_symlink() or not database_root.is_dir():
                raise BackupError("live database root is unsafe")
            displaced = self.state_root / (".restore-displaced-" + str(uuid.uuid4()))
            os.replace(str(database_root), str(displaced))
            try:
                os.replace(str(stage_database), str(database_root))
            except Exception:
                os.replace(str(displaced), str(database_root))
                raise
            shutil.rmtree(str(displaced))
            receipt: Dict[str, Any] = {
                "ok": True,
                "restore_id": "urn:hapa:language:restore:" + str(uuid.uuid4()),
                "restored_at": utc_now(),
                "backup_id": verification["backup_id"],
                "manifest_digest": verification["manifest_digest"],
                "rollback_backup": rollback["path"],
                "migration_audit": migration_audit,
            }
            audit_root = self.state_root / "recovery"
            _private_directory(audit_root)
            audit_path = audit_root / (receipt["restore_id"].rsplit(":", 1)[-1] + ".json")
            receipt["audit_path"] = str(audit_path)
            _atomic_write(audit_path, (canonical_json(receipt) + "\n").encode("utf-8"))
            return receipt
        finally:
            if stage_root.exists():
                shutil.rmtree(str(stage_root))

    restore_backup = restore


def create_backup(
    state_root: Union[str, Path, Storage],
    destination: Optional[Union[str, Path]] = None,
    *,
    verifier: Optional[Any] = None,
) -> Dict[str, Any]:
    return BackupManager(state_root, verifier=verifier).create(destination)


def verify_backup(
    backup_path: Union[str, Path],
    *,
    state_root: Optional[Union[str, Path, Storage]] = None,
    verifier: Optional[Any] = None,
) -> Dict[str, Any]:
    if state_root is None:
        # Verification does not consume the manager's live databases, but a
        # temporary state root keeps construction free of ambient user state.
        temporary = tempfile.TemporaryDirectory()
        try:
            return BackupManager(temporary.name, verifier=verifier).verify(
                backup_path, verifier=verifier
            )
        finally:
            temporary.cleanup()
    return BackupManager(state_root, verifier=verifier).verify(backup_path, verifier=verifier)


def restore_backup(
    state_root: Union[str, Path, Storage],
    backup_path: Union[str, Path],
    *,
    verifier: Optional[Any] = None,
    rollback_destination: Optional[Union[str, Path]] = None,
) -> Dict[str, Any]:
    return BackupManager(state_root, verifier=verifier).restore(
        backup_path,
        verifier=verifier,
        rollback_destination=rollback_destination,
    )


DatabaseBackup = BackupManager
