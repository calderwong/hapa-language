"""Immutable WikiDict snapshot lineage, streamed diffs, and safe activation.

The store never edits corpus/source rows or snapshot databases.  It registers
verified query providers, writes content-addressed diff sidecars, and changes
one small active pointer only after a matching full-data backup verification
and offline restore drill have been supplied.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import stat
import tempfile
import uuid
from pathlib import Path
from typing import Any, Dict, Iterator, List, Mapping, Optional, Tuple, Union

from .events import canonical_json, utc_now
from .corpus_query import CurrentSnapshotIndex, LegacySnapshotIndex


LINEAGE_REGISTRATION_SCHEMA = "hapa.language.wikidict-snapshot-registration.v1"
LINEAGE_DIFF_SCHEMA = "hapa.language.wikidict-snapshot-diff.v1"
LINEAGE_EVENT_SCHEMA = "hapa.language.wikidict-snapshot-diff-event.v1"
LINEAGE_SAFETY_SCHEMA = "hapa.language.wikidict-activation-safety-proof.v1"
LINEAGE_POINTER_SCHEMA = "hapa.language.wikidict-active-snapshot.v1"
LINEAGE_TRANSITION_SCHEMA = "hapa.language.wikidict-activation-transition.v1"
LINEAGE_COMMIT_SCHEMA = "hapa.language.wikidict-activation-commit.v1"
MAX_DIFF_SAMPLE = 25
MAX_EVIDENCE_ID_BYTES = 8192
_DIGEST_RE = re.compile(r"^[0-9a-f]{64}$")
_REASON_CODES = frozenset(
    {
        "initial_verified_activation",
        "verified_snapshot_refresh",
        "rollback_after_regression",
        "operator_disaster_recovery",
    }
)


class SnapshotLineageError(RuntimeError):
    """A lineage registration, diff, recovery, or activation failed closed."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


def _sha(value: Any) -> str:
    return hashlib.sha256(canonical_json(value).encode("utf-8")).hexdigest()


def _receipt_sha(value: Mapping[str, Any], field: str = "receipt_sha256") -> str:
    return _sha({key: item for key, item in value.items() if key != field})


def _file_sha(path: Path) -> Tuple[int, str]:
    if path.is_symlink():
        raise SnapshotLineageError("unsafe_file", "lineage files cannot be symbolic links")
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_CLOEXEC", 0)
    try:
        descriptor = os.open(str(path), flags)
    except OSError as exc:
        raise SnapshotLineageError("lineage_file_missing", "lineage file is unavailable") from exc
    digest = hashlib.sha256()
    length = 0
    try:
        details = os.fstat(descriptor)
        if not stat.S_ISREG(details.st_mode) or details.st_nlink != 1:
            raise SnapshotLineageError("unsafe_file", "lineage files must be single-link regular files")
        while True:
            chunk = os.read(descriptor, 1024 * 1024)
            if not chunk:
                break
            digest.update(chunk)
            length += len(chunk)
    finally:
        os.close(descriptor)
    return length, digest.hexdigest()


def _read_json(path: Path) -> Dict[str, Any]:
    length, _ = _file_sha(path)
    if length > 32 * 1024 * 1024:
        raise SnapshotLineageError("lineage_receipt_oversize", "lineage receipt exceeds its bound")
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (UnicodeError, json.JSONDecodeError) as exc:
        raise SnapshotLineageError("lineage_receipt_invalid", "lineage receipt is invalid JSON") from exc
    if not isinstance(value, dict):
        raise SnapshotLineageError("lineage_receipt_invalid", "lineage receipt must be an object")
    return value


def _write_json(path: Path, value: Mapping[str, Any], *, exclusive: bool = False) -> None:
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    raw = (canonical_json(value) + "\n").encode("utf-8")
    flags = os.O_WRONLY | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0)
    flags |= os.O_EXCL if exclusive else os.O_TRUNC
    descriptor = os.open(str(path), flags, 0o600)
    try:
        view = memoryview(raw)
        while view:
            count = os.write(descriptor, view)
            if count <= 0:
                raise SnapshotLineageError("lineage_write_stalled", "lineage write stalled")
            view = view[count:]
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def _write_json_atomic(path: Path, value: Mapping[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    temporary = path.parent / ("." + path.name + "." + uuid.uuid4().hex)
    _write_json(temporary, value, exclusive=True)
    os.replace(str(temporary), str(path))
    _fsync_directory(path.parent)


def _fsync_directory(path: Path) -> None:
    descriptor = os.open(str(path), os.O_RDONLY | getattr(os, "O_CLOEXEC", 0))
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def _canonical_root(value: Union[str, Path]) -> Path:
    raw = os.path.abspath(os.fspath(Path(value).expanduser()))
    if raw == os.path.sep:
        raise SnapshotLineageError("state_root_unsafe", "lineage state root cannot be filesystem root")
    path = Path(raw)
    if path.is_symlink() or not path.is_dir():
        raise SnapshotLineageError("state_root_unsafe", "lineage state root must be a real directory")
    return path


def _provider_digest(provider: Any) -> str:
    if provider.kind == "legacy_slice":
        return str(provider.receipt["receipt_sha256"])
    return str(provider.receipt["receipt_digest"])


def _provider_content_digest(provider: Any) -> str:
    if provider.kind == "legacy_slice":
        return str(provider.receipt["index_content_sha256"])
    return str(provider.receipt["semantic_digest"])


def _provider_count(provider: Any) -> int:
    if provider.kind == "legacy_slice":
        return int(provider.receipt["row_count"])
    return int(provider.receipt["counts"]["directed_topic_edges"])


def activation_safety_proof(
    snapshot_id: str,
    backup_verification: Mapping[str, Any],
    restore_verification: Mapping[str, Any],
    *,
    registration_receipt_sha256: str,
    registration_member_sha256: str,
    provider_backup_members: Optional[List[Mapping[str, Any]]] = None,
    current_refresh_closure_sha256: Optional[str] = None,
    legacy_query_closure_sha256: Optional[str] = None,
) -> Dict[str, Any]:
    """Bind one verified full-data backup and its offline restore drill."""

    backup = dict(backup_verification)
    restore = dict(restore_verification)
    manifest_value = backup.get("manifest")
    manifest_object = dict(manifest_value) if isinstance(manifest_value, Mapping) else {}
    backup_id = backup.get("backup_id", manifest_object.get("backup_id"))
    manifest = backup.get("manifest_digest")
    if (
        backup.get("ok") is not True
        or restore.get("ok") is not True
        or restore.get("offline") is not True
        or not isinstance(backup_id, str)
        or restore.get("backup_id") != backup_id
        or not isinstance(manifest, str)
        or _DIGEST_RE.fullmatch(manifest) is None
        or restore.get("manifest_digest") != manifest
        or _DIGEST_RE.fullmatch(registration_receipt_sha256) is None
        or _DIGEST_RE.fullmatch(registration_member_sha256) is None
    ):
        raise SnapshotLineageError(
            "activation_safety_invalid",
            "activation requires the same verified full-data backup and offline restore drill",
        )
    provider_members = [dict(item) for item in (provider_backup_members or [])]
    if provider_members != sorted(
        provider_members, key=lambda item: (str(item.get("role")), str(item.get("path")))
    ):
        raise SnapshotLineageError(
            "activation_provider_members_invalid",
            "activation provider members must be deterministically ordered",
        )
    seen_paths = set()
    for member in provider_members:
        if (
            set(member) != {"path", "scope", "role", "sha256", "byte_length"}
            or not isinstance(member.get("path"), str)
            or not member["path"]
            or member["path"] in seen_paths
            or not isinstance(member.get("scope"), str)
            or not member["scope"]
            or not isinstance(member.get("role"), str)
            or not member["role"]
            or not isinstance(member.get("sha256"), str)
            or _DIGEST_RE.fullmatch(member["sha256"]) is None
            or not isinstance(member.get("byte_length"), int)
            or isinstance(member.get("byte_length"), bool)
            or member["byte_length"] < 0
        ):
            raise SnapshotLineageError(
                "activation_provider_members_invalid",
                "activation provider backup membership is invalid",
            )
        seen_paths.add(member["path"])
    closure_digests = [
        value
        for value in (
            current_refresh_closure_sha256,
            legacy_query_closure_sha256,
        )
        if value is not None
    ]
    if (
        bool(provider_members) != (len(closure_digests) == 1)
        or len(closure_digests) > 1
        or any(
            not isinstance(value, str) or _DIGEST_RE.fullmatch(value) is None
            for value in closure_digests
        )
    ):
        raise SnapshotLineageError(
            "activation_provider_members_invalid",
            "exactly one provider closure digest must accompany provider membership",
        )
    basis = {
        "schema": LINEAGE_SAFETY_SCHEMA,
        "snapshot_id": snapshot_id,
        "backup_id": backup_id,
        "manifest_digest": manifest,
        "registration_receipt_sha256": registration_receipt_sha256,
        "registration_member_sha256": registration_member_sha256,
        "provider_backup_members": provider_members,
        "current_refresh_closure_sha256": current_refresh_closure_sha256,
        "legacy_query_closure_sha256": legacy_query_closure_sha256,
        "backup_verified": True,
        "offline_restore_drill_verified": True,
        "proof_scope": "operator_supplied_verified_full_data_cut",
    }
    return {**basis, "proof_sha256": _sha(basis)}


def _validate_safety(value: Mapping[str, Any], snapshot_id: str) -> Dict[str, Any]:
    proof = dict(value)
    provider_members = proof.get("provider_backup_members", [])
    closure_sha256 = proof.get("current_refresh_closure_sha256")
    legacy_closure_sha256 = proof.get("legacy_query_closure_sha256")
    if not isinstance(provider_members, list):
        raise SnapshotLineageError("activation_safety_invalid", "activation provider membership is invalid")
    normalized_members = [dict(item) for item in provider_members if isinstance(item, Mapping)]
    if len(normalized_members) != len(provider_members):
        raise SnapshotLineageError("activation_safety_invalid", "activation provider membership is invalid")
    try:
        activation_safety_proof(
            snapshot_id,
            {"ok": True, "backup_id": proof.get("backup_id"), "manifest_digest": proof.get("manifest_digest")},
            {
                "ok": True,
                "offline": True,
                "backup_id": proof.get("backup_id"),
                "manifest_digest": proof.get("manifest_digest"),
            },
            registration_receipt_sha256=str(proof.get("registration_receipt_sha256")),
            registration_member_sha256=str(proof.get("registration_member_sha256")),
            provider_backup_members=normalized_members,
            current_refresh_closure_sha256=closure_sha256,
            legacy_query_closure_sha256=legacy_closure_sha256,
        )
    except SnapshotLineageError as exc:
        raise SnapshotLineageError("activation_safety_invalid", "activation safety proof is invalid") from exc
    if (
        proof.get("schema") != LINEAGE_SAFETY_SCHEMA
        or proof.get("snapshot_id") != snapshot_id
        or proof.get("backup_verified") is not True
        or proof.get("offline_restore_drill_verified") is not True
        or not isinstance(proof.get("manifest_digest"), str)
        or _DIGEST_RE.fullmatch(proof["manifest_digest"]) is None
        or not isinstance(proof.get("registration_receipt_sha256"), str)
        or _DIGEST_RE.fullmatch(proof["registration_receipt_sha256"]) is None
        or not isinstance(proof.get("registration_member_sha256"), str)
        or _DIGEST_RE.fullmatch(proof["registration_member_sha256"]) is None
        or proof.get("proof_sha256") != _receipt_sha(proof, "proof_sha256")
    ):
        raise SnapshotLineageError("activation_safety_invalid", "activation safety proof is invalid")
    return proof


def _impact_key(content: Optional[Mapping[str, Any]]) -> Tuple[str, str]:
    if isinstance(content, list):
        content = next((item for item in content if isinstance(item, Mapping)), None)
    if not content:
        return "unknown", "unknown>unknown"
    source = str(content.get("source_language") or "unknown")
    target = str(content.get("target_language") or "-")
    return source, source + ">" + target


def _next_group(
    iterator: Iterator[Tuple[str, str, Dict[str, Any]]],
    pending: Optional[Tuple[str, str, Dict[str, Any]]],
) -> Tuple[Optional[Tuple[str, List[Tuple[str, Dict[str, Any]]]]], Optional[Tuple[str, str, Dict[str, Any]]]]:
    first = pending
    if first is None:
        try:
            first = next(iterator)
        except StopIteration:
            return None, None
    identity = first[0]
    values = [(first[1], first[2])]
    while True:
        try:
            row = next(iterator)
        except StopIteration:
            return (identity, values), None
        if row[0] != identity:
            return (identity, values), row
        values.append((row[1], row[2]))


class SnapshotLineageStore:
    """Register verified snapshots, stream diffs, and own the active pointer."""

    def __init__(self, state_root: Union[str, Path]) -> None:
        self.state_root = _canonical_root(state_root)
        self.root = self.state_root / "wikidict-lineage"
        self.registrations = self.root / "registrations"
        self.diffs = self.root / "diffs" / "sha256"
        self.transitions = self.root / "transitions"
        self.commits = self.root / "commits"
        for path in (self.registrations, self.diffs, self.transitions, self.commits):
            path.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.active_path = self.root / "active.json"
        self.active_mirror_path = self.state_root / "receipts" / "diff" / "active.json"
        self.journal_path = self.root / "activation.pending.json"
        self.recover()

    @staticmethod
    def _open_provider(value: Union[str, Path, LegacySnapshotIndex, CurrentSnapshotIndex]) -> Tuple[Any, bool]:
        if isinstance(value, (LegacySnapshotIndex, CurrentSnapshotIndex)):
            return value, False
        path = Path(value).expanduser().absolute()
        receipt = _read_json(path / "receipt.json")
        if receipt.get("snapshot_kind") == "legacy_slice":
            return LegacySnapshotIndex(path), True
        if receipt.get("truth_state") == "current_staged":
            return CurrentSnapshotIndex(path), True
        raise SnapshotLineageError("snapshot_provider_unknown", "snapshot provider kind is unknown")

    def register(
        self, provider_value: Union[str, Path, LegacySnapshotIndex, CurrentSnapshotIndex]
    ) -> Dict[str, Any]:
        provider, owned = self._open_provider(provider_value)
        try:
            snapshot_id = provider.snapshot_id
            key = _sha(snapshot_id)
            path = self.registrations / (key + ".json")
            public_path = self.state_root / "receipts" / "diff" / ("snapshot-" + key + ".json")
            if path.exists() or public_path.exists():
                receipt = self.registration(snapshot_id)
                if receipt["snapshot_id"] != snapshot_id:
                    raise SnapshotLineageError("snapshot_registration_conflict", "registration key conflicts")
                if (
                    receipt["provider_receipt_sha256"] != _provider_digest(provider)
                    or receipt["provider_content_sha256"] != _provider_content_digest(provider)
                    or receipt["row_count"] != _provider_count(provider)
                    or receipt["coverage_sha256"] != _sha(provider.coverage())
                ):
                    raise SnapshotLineageError("snapshot_registration_conflict", "provider differs from registration")
                return receipt
            coverage = provider.coverage()
            try:
                relative = provider.root.relative_to(self.state_root).as_posix()
                locator = {"kind": "state_relative", "path": relative}
            except ValueError:
                locator = {"kind": "external_absolute", "path": str(provider.root)}
            basis = {
                "schema": LINEAGE_REGISTRATION_SCHEMA,
                "snapshot_id": snapshot_id,
                "snapshot_kind": provider.kind,
                "provider_locator": locator,
                "provider_receipt_sha256": _provider_digest(provider),
                "provider_content_sha256": _provider_content_digest(provider),
                "row_count": _provider_count(provider),
                "coverage_sha256": _sha(coverage),
                "registered_at": utc_now(),
                "immutable": True,
                "production_current_claimed": False,
            }
            receipt = {**basis, "receipt_sha256": _sha(basis)}
            _write_json(path, receipt, exclusive=True)
            _write_json(public_path, receipt, exclusive=True)
            return receipt
        finally:
            if owned:
                provider.close()

    def register_legacy(self, value: Union[str, Path, LegacySnapshotIndex]) -> Dict[str, Any]:
        return self.register(value)

    def register_current(self, value: Union[str, Path, CurrentSnapshotIndex]) -> Dict[str, Any]:
        return self.register(value)

    def _validate_registration(self, value: Mapping[str, Any]) -> Dict[str, Any]:
        receipt = dict(value)
        if (
            receipt.get("schema") != LINEAGE_REGISTRATION_SCHEMA
            or receipt.get("receipt_sha256") != _receipt_sha(receipt)
            or receipt.get("snapshot_kind") not in {"legacy_slice", "current_staged"}
            or receipt.get("immutable") is not True
            or receipt.get("production_current_claimed") is not False
            or not isinstance(receipt.get("provider_locator"), Mapping)
            or receipt["provider_locator"].get("kind") not in {
                "state_relative",
                "external_absolute",
            }
            or not isinstance(receipt["provider_locator"].get("path"), str)
        ):
            raise SnapshotLineageError("snapshot_registration_invalid", "snapshot registration is invalid")
        return receipt

    def registration(self, snapshot_id: str) -> Dict[str, Any]:
        path = self.registrations / (_sha(snapshot_id) + ".json")
        if not path.exists():
            public = self.state_root / "receipts" / "diff" / (
                "snapshot-" + _sha(snapshot_id) + ".json"
            )
            receipt = self._validate_registration(_read_json(public))
            if receipt.get("snapshot_id") != snapshot_id:
                raise SnapshotLineageError("snapshot_registration_invalid", "snapshot registration identity differs")
            _write_json(path, receipt, exclusive=True)
        receipt = self._validate_registration(_read_json(path))
        if receipt.get("snapshot_id") != snapshot_id:
            raise SnapshotLineageError("snapshot_registration_invalid", "snapshot registration identity differs")
        return receipt

    def open_snapshot(self, snapshot_id: str) -> Any:
        registration = self.registration(snapshot_id)
        locator = registration["provider_locator"]
        provider_path = (
            self.state_root / locator["path"]
            if locator["kind"] == "state_relative"
            else Path(locator["path"])
        )
        provider, _ = self._open_provider(provider_path)
        if (
            provider.snapshot_id != snapshot_id
            or _provider_digest(provider) != registration["provider_receipt_sha256"]
            or _provider_content_digest(provider) != registration["provider_content_sha256"]
            or _provider_count(provider) != registration["row_count"]
            or _sha(provider.coverage()) != registration["coverage_sha256"]
        ):
            provider.close()
            raise SnapshotLineageError("snapshot_provider_drift", "registered provider no longer verifies")
        return provider

    def make_activation_safety_proof(
        self,
        snapshot_id: str,
        backup_verification: Mapping[str, Any],
        restore_verification: Mapping[str, Any],
    ) -> Dict[str, Any]:
        """Prove the verified full-data cut contains this registration receipt."""

        registration = self.registration(snapshot_id)
        manifest = backup_verification.get("manifest")
        if not isinstance(manifest, Mapping) or not isinstance(manifest.get("members"), list):
            raise SnapshotLineageError(
                "activation_backup_manifest_missing",
                "use FullDataBackupManager.verify output so membership can be proven",
            )
        key = _sha(snapshot_id)
        logical_path = "receipts/diff/snapshot-%s.json" % key
        members = [
            item
            for item in manifest["members"]
            if isinstance(item, Mapping) and item.get("path") == logical_path
        ]
        registration_path = self.state_root / "receipts" / "diff" / ("snapshot-" + key + ".json")
        _, member_sha = _file_sha(registration_path)
        if len(members) != 1 or members[0].get("sha256") != member_sha:
            raise SnapshotLineageError(
                "activation_registration_not_backed_up",
                "verified full-data backup does not contain the selected snapshot registration",
            )
        provider_members: List[Mapping[str, Any]] = []
        current_refresh_closure_sha256: Optional[str] = None
        legacy_query_closure_sha256: Optional[str] = None
        if registration["snapshot_kind"] == "current_staged":
            backup_current = backup_verification.get("current_refresh_audit")
            restore_current = restore_verification.get("current_refresh_audit")
            if (
                not isinstance(backup_current, Mapping)
                or not isinstance(restore_current, Mapping)
                or dict(backup_current) != dict(restore_current)
                or backup_current.get("status") != "included"
                or not isinstance(backup_current.get("closure_sha256"), str)
                or _DIGEST_RE.fullmatch(str(backup_current["closure_sha256"])) is None
                or not isinstance(backup_current.get("snapshots"), list)
            ):
                raise SnapshotLineageError(
                    "activation_current_restore_unproven",
                    "current activation requires the same deeply verified provider closure in backup and restore",
                )
            selected = [
                item
                for item in backup_current["snapshots"]
                if isinstance(item, Mapping) and item.get("snapshot_id") == snapshot_id
            ]
            if len(selected) != 1 or not isinstance(
                selected[0].get("provider_members"), list
            ):
                raise SnapshotLineageError(
                    "activation_current_provider_missing",
                    "the verified full-data cut does not contain the selected current provider",
                )
            raw_provider_members = selected[0]["provider_members"]
            if any(not isinstance(item, Mapping) for item in raw_provider_members):
                raise SnapshotLineageError(
                    "activation_current_provider_unbound",
                    "current activation provider membership is malformed",
                )
            provider_members = [dict(item) for item in raw_provider_members]
            manifest_members = {
                str(item.get("path")): item
                for item in manifest["members"]
                if isinstance(item, Mapping)
            }
            required_scopes = {
                "current_refresh_snapshot_receipt",
                "current_refresh_snapshot_database",
                "current_refresh_acquisition_receipt",
                "current_refresh_artifact_object",
            }
            observed_scopes = set()
            for provider_member in provider_members:
                manifest_member = manifest_members.get(str(provider_member.get("path")))
                if (
                    manifest_member is None
                    or manifest_member.get("scope") != provider_member.get("scope")
                    or manifest_member.get("sha256") != provider_member.get("sha256")
                    or manifest_member.get("byte_length")
                    != provider_member.get("byte_length")
                ):
                    raise SnapshotLineageError(
                        "activation_current_provider_unbound",
                        "current activation provider membership differs from the verified manifest",
                    )
                observed_scopes.add(provider_member.get("scope"))
            artifact_records = selected[0].get("artifact_record_count")
            dumpstatus_records = selected[0].get("dumpstatus_record_count")
            if (
                not isinstance(artifact_records, int)
                or isinstance(artifact_records, bool)
                or artifact_records <= 0
                or not isinstance(dumpstatus_records, int)
                or isinstance(dumpstatus_records, bool)
                or dumpstatus_records < 0
            ):
                raise SnapshotLineageError(
                    "activation_current_closure_incomplete",
                    "current activation closure counts are invalid",
                )
            expected_records = artifact_records + dumpstatus_records
            if (
                observed_scopes != required_scopes
                or expected_records <= 0
                or sum(
                    item.get("scope") == "current_refresh_acquisition_receipt"
                    for item in provider_members
                )
                != expected_records
                or sum(
                    item.get("scope") == "current_refresh_artifact_object"
                    for item in provider_members
                )
                != expected_records
            ):
                raise SnapshotLineageError(
                    "activation_current_closure_incomplete",
                    "current activation requires every acquisition receipt and source object",
                )
            current_refresh_closure_sha256 = str(
                backup_current["closure_sha256"]
            )
        elif registration["snapshot_kind"] == "legacy_slice":
            backup_legacy = backup_verification.get("legacy_query_audit")
            restore_legacy = restore_verification.get("legacy_query_audit")
            if (
                not isinstance(backup_legacy, Mapping)
                or not isinstance(restore_legacy, Mapping)
                or dict(backup_legacy) != dict(restore_legacy)
                or backup_legacy.get("status") != "included"
                or not isinstance(backup_legacy.get("closure_sha256"), str)
                or _DIGEST_RE.fullmatch(str(backup_legacy["closure_sha256"]))
                is None
                or not isinstance(backup_legacy.get("snapshots"), list)
            ):
                raise SnapshotLineageError(
                    "activation_legacy_restore_unproven",
                    "legacy activation requires the same deeply verified provider closure in backup and restore",
                )
            selected = [
                item
                for item in backup_legacy["snapshots"]
                if isinstance(item, Mapping) and item.get("snapshot_id") == snapshot_id
            ]
            if len(selected) != 1 or not isinstance(
                selected[0].get("provider_members"), list
            ):
                raise SnapshotLineageError(
                    "activation_legacy_provider_missing",
                    "the verified full-data cut does not contain the selected legacy provider",
                )
            selected_snapshot = selected[0]
            if (
                selected_snapshot.get("registration_receipt_sha256")
                != registration["receipt_sha256"]
                or selected_snapshot.get("provider_receipt_sha256")
                != registration["provider_receipt_sha256"]
                or selected_snapshot.get("provider_content_sha256")
                != registration["provider_content_sha256"]
                or selected_snapshot.get("row_count") != registration["row_count"]
            ):
                raise SnapshotLineageError(
                    "activation_legacy_provider_unbound",
                    "legacy provider closure differs from the selected registration",
                )
            raw_provider_members = selected_snapshot["provider_members"]
            if any(not isinstance(item, Mapping) for item in raw_provider_members):
                raise SnapshotLineageError(
                    "activation_legacy_provider_unbound",
                    "legacy activation provider membership is malformed",
                )
            provider_members = [dict(item) for item in raw_provider_members]
            manifest_members = {
                str(item.get("path")): item
                for item in manifest["members"]
                if isinstance(item, Mapping)
            }
            observed_scopes = set()
            for provider_member in provider_members:
                manifest_member = manifest_members.get(str(provider_member.get("path")))
                if (
                    manifest_member is None
                    or manifest_member.get("scope") != provider_member.get("scope")
                    or manifest_member.get("sha256") != provider_member.get("sha256")
                    or manifest_member.get("byte_length")
                    != provider_member.get("byte_length")
                ):
                    raise SnapshotLineageError(
                        "activation_legacy_provider_unbound",
                        "legacy activation provider membership differs from the verified manifest",
                    )
                observed_scopes.add(provider_member.get("scope"))
            if (
                len(provider_members) != 2
                or observed_scopes
                != {
                    "legacy_query_snapshot_receipt",
                    "legacy_query_snapshot_database",
                }
                or {item.get("role") for item in provider_members}
                != {"provider_receipt", "provider_database"}
            ):
                raise SnapshotLineageError(
                    "activation_legacy_closure_incomplete",
                    "legacy activation requires the exact provider receipt and database",
                )
            legacy_query_closure_sha256 = str(backup_legacy["closure_sha256"])
        return activation_safety_proof(
            snapshot_id,
            backup_verification,
            restore_verification,
            registration_receipt_sha256=registration["receipt_sha256"],
            registration_member_sha256=member_sha,
            provider_backup_members=provider_members,
            current_refresh_closure_sha256=current_refresh_closure_sha256,
            legacy_query_closure_sha256=legacy_query_closure_sha256,
        )

    def _diff_key(self, before: Mapping[str, Any], after: Mapping[str, Any]) -> str:
        return _sha(
            {
                "schema": LINEAGE_DIFF_SCHEMA,
                "from_registration": before["receipt_sha256"],
                "to_registration": after["receipt_sha256"],
            }
        )

    def diff(self, from_snapshot_id: str, to_snapshot_id: str) -> Dict[str, Any]:
        before_registration = self.registration(from_snapshot_id)
        after_registration = self.registration(to_snapshot_id)
        key = self._diff_key(before_registration, after_registration)
        final = self.diffs / key[:2] / key
        if final.exists():
            return self.verify_diff(final)
        public_receipt_path = self.state_root / "receipts" / "diff" / (key + ".json")
        prior_receipt = _read_json(public_receipt_path) if public_receipt_path.exists() else None
        final.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        staging_root = self.root / "staging"
        staging_root.mkdir(parents=True, exist_ok=True, mode=0o700)
        stage = Path(tempfile.mkdtemp(prefix=".diff-stage-", dir=str(staging_root)))
        events_path = stage / "events.ndjson"
        before = self.open_snapshot(from_snapshot_id)
        after = self.open_snapshot(to_snapshot_id)
        counts = {name: 0 for name in ("added", "changed", "removed", "conflicted", "unchanged")}
        language_impact: Dict[str, Dict[str, int]] = {}
        pair_impact: Dict[str, Dict[str, int]] = {}
        samples: List[Dict[str, Any]] = []
        event_digest = hashlib.sha256()
        event_bytes = 0
        event_count = 0

        def record(status: str, identity: str, old: Any, new: Any, descriptor: int) -> None:
            nonlocal event_bytes, event_count
            counts[status] += 1
            content = new if new is not None else old
            language, pair = _impact_key(content)
            language_impact.setdefault(language, {}).setdefault(status, 0)
            language_impact[language][status] += 1
            pair_impact.setdefault(pair, {}).setdefault(status, 0)
            pair_impact[pair][status] += 1
            event = {
                "schema": LINEAGE_EVENT_SCHEMA,
                "status": status,
                "identity": identity,
                "before": old,
                "after": new,
                "version_lineage": (
                    "unchanged_identity_new_evidence_version" if status == "changed" else None
                ),
            }
            raw = (canonical_json(event) + "\n").encode("utf-8")
            view = memoryview(raw)
            while view:
                written = os.write(descriptor, view)
                if written <= 0:
                    raise SnapshotLineageError("diff_write_stalled", "diff event write stalled")
                view = view[written:]
            event_digest.update(raw)
            event_bytes += len(raw)
            event_count += 1
            if len(samples) < MAX_DIFF_SAMPLE:
                samples.append(event)

        try:
            flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
            descriptor = os.open(str(events_path), flags, 0o600)
            try:
                if before.kind != after.kind:
                    comparison = "model_transition_not_row_comparable"
                else:
                    comparison = "stable_identity_row_diff"
                    left_iter = iter(before.identity_rows())
                    right_iter = iter(after.identity_rows())
                    left_pending = None
                    right_pending = None
                    left, left_pending = _next_group(left_iter, left_pending)
                    right, right_pending = _next_group(right_iter, right_pending)
                    while left is not None or right is not None:
                        if right is None or (left is not None and left[0] < right[0]):
                            record("removed", left[0], left[1][0][1], None, descriptor)
                            left, left_pending = _next_group(left_iter, left_pending)
                        elif left is None or right[0] < left[0]:
                            record("added", right[0], None, right[1][0][1], descriptor)
                            right, right_pending = _next_group(right_iter, right_pending)
                        else:
                            identity = left[0]
                            if len(left[1]) != 1 or len(right[1]) != 1:
                                record(
                                    "conflicted",
                                    identity,
                                    [item[1] for item in left[1]],
                                    [item[1] for item in right[1]],
                                    descriptor,
                                )
                            elif left[1][0][0] == right[1][0][0]:
                                counts["unchanged"] += 1
                            else:
                                record("changed", identity, left[1][0][1], right[1][0][1], descriptor)
                            left, left_pending = _next_group(left_iter, left_pending)
                            right, right_pending = _next_group(right_iter, right_pending)
                os.fsync(descriptor)
            finally:
                os.close(descriptor)
            before_coverage = before.coverage()
            after_coverage = after.coverage()
            basis = {
                "schema": LINEAGE_DIFF_SCHEMA,
                "diff_id": "urn:hapa:language:wikidict-diff:sha256:" + key,
                "from_snapshot_id": from_snapshot_id,
                "to_snapshot_id": to_snapshot_id,
                "from_registration_sha256": before_registration["receipt_sha256"],
                "to_registration_sha256": after_registration["receipt_sha256"],
                "comparison": comparison,
                "row_comparison_performed": comparison == "stable_identity_row_diff",
                "counts": counts,
                "language_impact": {k: language_impact[k] for k in sorted(language_impact)},
                "directed_pair_impact": {k: pair_impact[k] for k in sorted(pair_impact)},
                "before_coverage": before_coverage,
                "after_coverage": after_coverage,
                "event_count": event_count,
                "events_bytes": event_bytes,
                "events_sha256": event_digest.hexdigest(),
                "samples": samples,
                "built_at": prior_receipt.get("built_at") if prior_receipt is not None else utc_now(),
                "prior_snapshot_deleted": False,
                "production_current_claimed": False,
            }
            receipt = {**basis, "receipt_sha256": _sha(basis)}
            if prior_receipt is not None and prior_receipt != receipt:
                raise SnapshotLineageError("diff_receipt_conflict", "rebuilt diff receipt conflicts")
            _write_json(stage / "receipt.json", receipt, exclusive=True)
            os.replace(str(stage), str(final))
            _fsync_directory(final.parent)
            if not public_receipt_path.exists():
                _write_json(public_receipt_path, receipt, exclusive=True)
            return self.verify_diff(final)
        except Exception:
            shutil.rmtree(str(stage), ignore_errors=True)
            raise
        finally:
            before.close()
            after.close()

    def verify_diff(self, value: Union[str, Path, Mapping[str, Any]]) -> Dict[str, Any]:
        if isinstance(value, Mapping):
            receipt = dict(value)
            key = self._diff_key(
                self.registration(receipt.get("from_snapshot_id")),
                self.registration(receipt.get("to_snapshot_id")),
            )
            directory = self.diffs / key[:2] / key
        else:
            directory = Path(value).expanduser().absolute()
            receipt = _read_json(directory / "receipt.json")
        if (
            receipt.get("schema") != LINEAGE_DIFF_SCHEMA
            or receipt.get("receipt_sha256") != _receipt_sha(receipt)
            or receipt.get("comparison") not in {
                "stable_identity_row_diff",
                "model_transition_not_row_comparable",
            }
            or receipt.get("prior_snapshot_deleted") is not False
            or receipt.get("production_current_claimed") is not False
        ):
            raise SnapshotLineageError("diff_receipt_invalid", "diff receipt is invalid")
        length, digest = _file_sha(directory / "events.ndjson")
        if length != receipt.get("events_bytes") or digest != receipt.get("events_sha256"):
            raise SnapshotLineageError("diff_events_invalid", "diff event bytes do not verify")
        return receipt

    def recover(self) -> Dict[str, Any]:
        cleaned = 0
        staging = self.root / "staging"
        if staging.exists():
            for candidate in staging.glob(".diff-stage-*"):
                if candidate.is_symlink() or not candidate.is_dir():
                    raise SnapshotLineageError("staging_unsafe", "lineage staging entry is unsafe")
                shutil.rmtree(str(candidate))
                cleaned += 1
        for candidate in self.root.glob(".active-*.json"):
            if candidate.is_symlink() or not candidate.is_file():
                raise SnapshotLineageError("staging_unsafe", "activation staging entry is unsafe")
            candidate.unlink()
            cleaned += 1
        recovered = "none"
        if self.active_mirror_path.exists():
            mirror = self._validate_pointer(_read_json(self.active_mirror_path))
            if self.active_path.exists():
                if self._validate_pointer(_read_json(self.active_path)) != mirror:
                    raise SnapshotLineageError("active_pointer_conflict", "active pointer and backup mirror differ")
            else:
                _write_json(self.active_path, mirror, exclusive=True)
                self._commit_pointer(mirror)
                recovered = "active_pointer_restored_from_receipt_mirror"
        if self.journal_path.exists():
            journal = _read_json(self.journal_path)
            transition_id = journal.get("transition_id")
            if self.active_path.exists():
                pointer = self._validate_pointer(_read_json(self.active_path))
                if pointer.get("transition_id") == transition_id:
                    self._commit_pointer(pointer)
                    recovered = "committed_pointer_finalized"
                else:
                    recovered = "orphan_prepare_discarded"
            else:
                recovered = "orphan_prepare_discarded"
            self.journal_path.unlink()
            _fsync_directory(self.root)
        return {"stale_diff_stages_removed": cleaned, "activation_recovery": recovered}

    def _validate_pointer(self, value: Mapping[str, Any]) -> Dict[str, Any]:
        pointer = dict(value)
        if (
            pointer.get("schema") != LINEAGE_POINTER_SCHEMA
            or pointer.get("pointer_sha256") != _receipt_sha(pointer, "pointer_sha256")
            or pointer.get("reason_code") not in _REASON_CODES
        ):
            raise SnapshotLineageError("active_pointer_invalid", "active snapshot pointer is invalid")
        registration = self.registration(pointer["snapshot_id"])
        proof = _validate_safety(pointer["safety_proof"], pointer["snapshot_id"])
        if registration["snapshot_kind"] == "current_staged" and (
            not proof.get("provider_backup_members")
            or not isinstance(proof.get("current_refresh_closure_sha256"), str)
            or _DIGEST_RE.fullmatch(proof["current_refresh_closure_sha256"]) is None
        ):
            raise SnapshotLineageError(
                "active_current_provider_unproven",
                "an active current pointer must bind its restored provider closure",
            )
        if registration["snapshot_kind"] == "legacy_slice" and (
            not proof.get("provider_backup_members")
            or not isinstance(proof.get("legacy_query_closure_sha256"), str)
            or _DIGEST_RE.fullmatch(proof["legacy_query_closure_sha256"]) is None
        ):
            raise SnapshotLineageError(
                "active_legacy_provider_unproven",
                "an active legacy pointer must bind its restored provider closure",
            )
        return pointer

    def _commit_pointer(self, pointer: Mapping[str, Any]) -> Dict[str, Any]:
        transition_id = str(pointer["transition_id"])
        path = self.commits / (_sha(transition_id) + ".json")
        basis = {
            "schema": LINEAGE_COMMIT_SCHEMA,
            "transition_id": transition_id,
            "snapshot_id": pointer["snapshot_id"],
            "pointer_sha256": pointer["pointer_sha256"],
            "status": "committed",
        }
        receipt = {**basis, "receipt_sha256": _sha(basis)}
        if path.exists():
            if _read_json(path) != receipt:
                raise SnapshotLineageError("activation_commit_conflict", "activation commit conflicts")
        else:
            _write_json(path, receipt, exclusive=True)
        public_path = self.state_root / "receipts" / "diff" / (
            "activation-" + _sha(transition_id) + ".json"
        )
        if public_path.exists():
            if _read_json(public_path) != dict(pointer):
                raise SnapshotLineageError("activation_receipt_conflict", "activation receipt conflicts")
        else:
            _write_json(public_path, pointer, exclusive=True)
        return receipt

    def activate(
        self,
        snapshot_id: str,
        *,
        reason_code: str,
        safety_proof: Mapping[str, Any],
        expected_previous_snapshot_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        if reason_code not in _REASON_CODES:
            raise SnapshotLineageError("activation_reason_invalid", "activation reason code is not allowed")
        self.registration(snapshot_id)
        proof = _validate_safety(safety_proof, snapshot_id)
        registration = self.registration(snapshot_id)
        if proof.get("registration_receipt_sha256") != registration["receipt_sha256"]:
            raise SnapshotLineageError(
                "activation_registration_unbound",
                "activation safety proof does not bind the selected registration",
            )
        if registration["snapshot_kind"] == "current_staged" and (
            not proof.get("provider_backup_members")
            or not isinstance(proof.get("current_refresh_closure_sha256"), str)
            or _DIGEST_RE.fullmatch(proof["current_refresh_closure_sha256"]) is None
        ):
            raise SnapshotLineageError(
                "activation_current_provider_unproven",
                "current activation requires a backed-up and restored provider closure",
            )
        if registration["snapshot_kind"] == "legacy_slice" and (
            not proof.get("provider_backup_members")
            or not isinstance(proof.get("legacy_query_closure_sha256"), str)
            or _DIGEST_RE.fullmatch(proof["legacy_query_closure_sha256"]) is None
        ):
            raise SnapshotLineageError(
                "activation_legacy_provider_unproven",
                "legacy activation requires a backed-up and restored provider closure",
            )
        previous = None
        if self.active_path.exists():
            current = self._validate_pointer(_read_json(self.active_path))
            previous = current["snapshot_id"]
            if previous == snapshot_id:
                return current
        if expected_previous_snapshot_id != previous:
            raise SnapshotLineageError("activation_compare_failed", "active snapshot changed or was not expected")
        transition_id = "urn:hapa:language:wikidict-activation:" + uuid.uuid4().hex
        activated_at = utc_now()
        transition_basis = {
            "schema": LINEAGE_TRANSITION_SCHEMA,
            "transition_id": transition_id,
            "snapshot_id": snapshot_id,
            "previous_snapshot_id": previous,
            "reason_code": reason_code,
            "safety_proof": proof,
            "prepared_at": activated_at,
            "status": "prepared",
        }
        transition = {**transition_basis, "receipt_sha256": _sha(transition_basis)}
        _write_json(self.transitions / (_sha(transition_id) + ".json"), transition, exclusive=True)
        journal = {
            "transition_id": transition_id,
            "transition_receipt_sha256": transition["receipt_sha256"],
        }
        _write_json(self.journal_path, journal, exclusive=True)
        pointer_basis = {
            "schema": LINEAGE_POINTER_SCHEMA,
            "transition_id": transition_id,
            "snapshot_id": snapshot_id,
            "previous_snapshot_id": previous,
            "reason_code": reason_code,
            "safety_proof": proof,
            "activated_at": activated_at,
        }
        pointer = {**pointer_basis, "pointer_sha256": _sha(pointer_basis)}
        temporary = self.root / (".active-" + uuid.uuid4().hex + ".json")
        _write_json(temporary, pointer, exclusive=True)
        os.replace(str(temporary), str(self.active_path))
        _fsync_directory(self.root)
        self._commit_pointer(pointer)
        _write_json_atomic(self.active_mirror_path, pointer)
        self.journal_path.unlink()
        _fsync_directory(self.root)
        return pointer

    def rollback(
        self,
        *,
        safety_proof: Mapping[str, Any],
        expected_active_snapshot_id: str,
    ) -> Dict[str, Any]:
        current = self.active()
        if current["snapshot_id"] != expected_active_snapshot_id:
            raise SnapshotLineageError("rollback_compare_failed", "active snapshot changed")
        previous = current.get("previous_snapshot_id")
        if not isinstance(previous, str) or not previous:
            raise SnapshotLineageError("rollback_unavailable", "no previous snapshot is recorded")
        return self.activate(
            previous,
            reason_code="rollback_after_regression",
            safety_proof=safety_proof,
            expected_previous_snapshot_id=expected_active_snapshot_id,
        )

    def active(self) -> Dict[str, Any]:
        if not self.active_path.exists():
            raise SnapshotLineageError("active_snapshot_missing", "no snapshot is active")
        pointer = self._validate_pointer(_read_json(self.active_path))
        self._commit_pointer(pointer)
        return pointer

    def resolve_evidence(self, snapshot_id: str, evidence_identity: str) -> Dict[str, Any]:
        if (
            not isinstance(evidence_identity, str)
            or not evidence_identity
            or len(evidence_identity.encode("utf-8")) > MAX_EVIDENCE_ID_BYTES
        ):
            raise SnapshotLineageError("evidence_identity_invalid", "evidence identity is invalid")
        provider = self.open_snapshot(snapshot_id)
        try:
            if provider.kind == "legacy_slice":
                row = provider.connection.execute(
                    "SELECT * FROM entries WHERE snapshot_id=? AND row_id=?",
                    (snapshot_id, evidence_identity),
                ).fetchone()
                if row is None:
                    status = "not_found_in_pinned_snapshot"
                    evidence = None
                else:
                    status = "resolved_historical_source_row"
                    evidence = {
                        "source_row_id": row["row_id"],
                        "source_path": row["source_path"],
                        "source_revision": row["source_revision"],
                        "line_number": int(row["line_number"]),
                        "source_utf8_hex": bytes(row["source_bytes"]).hex(),
                        "target_utf8_hex": None
                        if row["target_bytes"] is None
                        else bytes(row["target_bytes"]).hex(),
                    }
            else:
                parts = evidence_identity.split("|")
                if len(parts) != 3:
                    raise SnapshotLineageError("evidence_identity_invalid", "current evidence identity is invalid")
                row = provider.connection.execute(
                    "SELECT * FROM topic_edges WHERE qid=? AND source_language=? AND target_language=?",
                    tuple(parts),
                ).fetchone()
                status = "resolved_historical_topic_edge" if row is not None else "not_found_in_pinned_snapshot"
                evidence = None if row is None else {
                    "qid": row["qid"],
                    "source_language": row["source_language"],
                    "target_language": row["target_language"],
                    "source_utf8_hex": bytes(row["source_title"]).hex(),
                    "target_utf8_hex": bytes(row["target_title"]).hex(),
                }
            basis = {
                "schema": "hapa.language.wikidict-evidence-resolution.v1",
                "snapshot_id": snapshot_id,
                "evidence_identity": evidence_identity,
                "status": status,
                "evidence": evidence,
                "historical_snapshot_pinned": True,
            }
            return {**basis, "result_sha256": _sha(basis)}
        finally:
            provider.close()


__all__ = [
    "LINEAGE_DIFF_SCHEMA",
    "SnapshotLineageError",
    "SnapshotLineageStore",
    "activation_safety_proof",
]
