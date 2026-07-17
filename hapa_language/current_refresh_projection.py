"""Pure read-only projection for the locked WikiDict current refresh.

The production acquisition and builder deliberately own their mutations.  This
module does not construct either owner because their constructors create
managed directories.  It inspects only already-present immutable receipts,
objects, staged snapshots, and lineage records and never performs a capacity
preflight, recovery, registration, activation, or filesystem write.
"""

from __future__ import annotations

import hashlib
import os
import stat
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple, Union

from .events import canonical_json
from .wikidict_current_refresh import (
    ACQUISITION_RECEIPT_SCHEMA,
    CAPACITY_RECEIPT_TTL_SECONDS,
    CAPACITY_SCHEMA,
    DECISION_ID,
    EXPECTED_BUDGETS,
    HEX40_RE,
    HEX64_RE,
    LANGUAGES,
    PARTIAL_RECEIPT_SCHEMA,
    SNAPSHOT_DATE,
    TABLES,
    AcquisitionSpec,
    CurrentRefreshError,
    _capacity_receipt_digest,
    _parse_capacity_timestamp,
    _read_json,
    _receipt_digest,
    _validate_snapshot_receipt_contract,
    locked_manifest,
)
from .wikidict_lineage import (
    LINEAGE_POINTER_SCHEMA,
    LINEAGE_REGISTRATION_SCHEMA,
    _receipt_sha as _lineage_receipt_sha,
    _sha as _lineage_sha,
    _validate_safety,
)


STATUS_SCHEMA = "hapa.language.wikidict-current-refresh-status.v1"
MAX_INVENTORY_ENTRIES = 512
_LINEAGE_REASON_CODES = frozenset(
    {
        "initial_verified_activation",
        "verified_snapshot_refresh",
        "rollback_after_regression",
        "operator_disaster_recovery",
    }
)
_CAPACITY_CHECK_KEYS = frozenset(
    {
        "state_root_owner_write_probe",
        "selected_manifest_within_compressed_ceiling",
        "current_free_space_at_or_above_start_gate",
        "immediately_free_space_preserves_untouched_reserve",
        "budget_arithmetic_matches_start_gate",
        "physical_memory_measured",
        "physical_memory_supports_process_ceiling",
        "logical_cpu_count_measured",
        "current_rss_below_process_ceiling",
        "io_chunk_bounded_by_process_ceiling",
    }
)
_CAPACITY_FIELDS = frozenset(
    {
        "schema",
        "decision_id",
        "snapshot_date",
        "measured_at",
        "expires_at",
        "receipt_ttl_seconds",
        "append_only_observation",
        "measured_path",
        "filesystem_device",
        "measurements_are_current_not_frozen_adr_facts",
        "volume_total_bytes",
        "immediately_free_bytes",
        "important_usage_available_bytes",
        "important_usage_measurement",
        "estimated_reclaimable_bytes",
        "build_peak_bytes",
        "untouched_reserve_bytes",
        "available_for_start_gate_bytes",
        "capacity_basis",
        "free_bytes",
        "physical_memory_bytes",
        "logical_cpu_count",
        "current_process_max_rss_bytes",
        "budgets",
        "peak_allocation_components",
        "derived_peak_allocation_bytes",
        "derived_start_gate_bytes",
        "checks",
        "ok",
        "result",
        "capacity_blocked",
        "truth_state",
        "claim_limit",
        "receipt_digest",
    }
)


class CurrentRefreshProjectionError(RuntimeError):
    """A managed current-refresh read could not be proven safe or consistent."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


def _digest(value: Any) -> str:
    return hashlib.sha256(canonical_json(value).encode("utf-8")).hexdigest()


def _canonical_root(value: Union[str, Path]) -> Path:
    raw = os.path.abspath(os.fspath(Path(value).expanduser()))
    if raw == os.path.sep:
        raise CurrentRefreshProjectionError(
            "state_root_unsafe", "current-refresh state root cannot be filesystem root"
        )
    requested = Path(raw)
    if requested.is_symlink():
        raise CurrentRefreshProjectionError(
            "state_root_unsafe", "current-refresh state root is unsafe"
        )
    path = Path(os.path.realpath(raw))
    try:
        details = path.lstat()
    except FileNotFoundError as exc:
        raise CurrentRefreshProjectionError(
            "state_root_missing", "current-refresh state root is unavailable"
        ) from exc
    if (
        path.is_symlink()
        or not stat.S_ISDIR(details.st_mode)
        or (hasattr(os, "geteuid") and details.st_uid != os.geteuid())
    ):
        raise CurrentRefreshProjectionError(
            "state_root_unsafe", "current-refresh state root is unsafe"
        )
    return path


def _directory(path: Path, *, required: bool = False) -> Optional[Path]:
    try:
        details = path.lstat()
    except FileNotFoundError:
        if required:
            raise CurrentRefreshProjectionError(
                "managed_directory_missing", "required current-refresh directory is unavailable"
            )
        return None
    if (
        path.is_symlink()
        or not stat.S_ISDIR(details.st_mode)
        or (hasattr(os, "geteuid") and details.st_uid != os.geteuid())
    ):
        raise CurrentRefreshProjectionError(
            "managed_directory_unsafe", "current-refresh managed directory is unsafe"
        )
    return path


def _entries(path: Path) -> List[Path]:
    values = list(path.iterdir())
    if len(values) > MAX_INVENTORY_ENTRIES:
        raise CurrentRefreshProjectionError(
            "managed_inventory_oversize", "current-refresh inventory exceeds its bound"
        )
    return sorted(values, key=lambda item: item.name)


def _read_receipt(path: Path) -> Dict[str, Any]:
    try:
        return _read_json(path)
    except CurrentRefreshError as first:
        # Immutable receipts are created with O_EXCL and therefore become
        # visible just before their bounded write completes.  One immediate
        # read retry tolerates that publication boundary without mutating it.
        try:
            return _read_json(path)
        except CurrentRefreshError as second:
            raise CurrentRefreshProjectionError(second.code, second.message) from first


def _hash_regular(path: Path) -> Tuple[int, str, str]:
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_CLOEXEC", 0)
    try:
        descriptor = os.open(str(path), flags)
    except OSError as exc:
        raise CurrentRefreshProjectionError(
            "managed_file_missing", "current-refresh managed file is unavailable"
        ) from exc
    sha1 = hashlib.sha1()
    sha256 = hashlib.sha256()
    total = 0
    try:
        details = os.fstat(descriptor)
        if (
            not stat.S_ISREG(details.st_mode)
            or details.st_nlink != 1
            or (hasattr(os, "geteuid") and details.st_uid != os.geteuid())
        ):
            raise CurrentRefreshProjectionError(
                "managed_file_unsafe", "current-refresh managed file is unsafe"
            )
        while True:
            chunk = os.read(descriptor, 1024 * 1024)
            if not chunk:
                break
            total += len(chunk)
            sha1.update(chunk)
            sha256.update(chunk)
        final = os.fstat(descriptor)
        if (
            final.st_dev != details.st_dev
            or final.st_ino != details.st_ino
            or final.st_size != details.st_size
            or final.st_mtime_ns != details.st_mtime_ns
        ):
            raise CurrentRefreshProjectionError(
                "managed_file_changed", "current-refresh managed file changed during inspection"
            )
    finally:
        os.close(descriptor)
    return total, sha1.hexdigest(), sha256.hexdigest()


def _regular_size(path: Path) -> Optional[int]:
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_CLOEXEC", 0)
    try:
        descriptor = os.open(str(path), flags)
    except FileNotFoundError:
        return None
    except OSError as exc:
        raise CurrentRefreshProjectionError(
            "managed_file_unavailable", "current-refresh managed file is unavailable"
        ) from exc
    try:
        details = os.fstat(descriptor)
        if (
            not stat.S_ISREG(details.st_mode)
            or details.st_nlink != 1
            or (hasattr(os, "geteuid") and details.st_uid != os.geteuid())
        ):
            raise CurrentRefreshProjectionError(
                "managed_file_unsafe", "current-refresh managed file is unsafe"
            )
        return int(details.st_size)
    finally:
        os.close(descriptor)


def _specs() -> List[AcquisitionSpec]:
    manifest = locked_manifest()
    values: List[AcquisitionSpec] = []
    for row in manifest["dumpstatus_manifests"]:
        values.append(
            AcquisitionSpec(
                key="%s-%s-dumpstatus" % (row["language"], SNAPSHOT_DATE),
                language=str(row["language"]),
                table="dumpstatus",
                snapshot_date=SNAPSHOT_DATE,
                filename="dumpstatus.json",
                source_url=str(row["url"]),
                expected_bytes=int(row["observed_bytes"]),
                expected_sha1=None,
                expected_sha256=str(row["observed_sha256"]),
                synthetic=False,
            )
        )
    for row in manifest["artifacts"]:
        values.append(
            AcquisitionSpec(
                key="%s-%s-%s" % (row["language"], SNAPSHOT_DATE, row["table"]),
                language=str(row["language"]),
                table=str(row["table"]),
                snapshot_date=SNAPSHOT_DATE,
                filename=str(row["filename"]),
                source_url=str(row["url"]),
                expected_bytes=int(row["bytes"]),
                expected_sha1=str(row["official_sha1"]),
                expected_sha256=None,
                synthetic=False,
            )
        )
    for spec in values:
        spec.validate()
    return sorted(values, key=lambda item: (item.language, item.table))


def _spec_id(spec: AcquisitionSpec) -> str:
    return _digest(spec.as_dict())


def _verified_receipt(root: Path, spec: AcquisitionSpec) -> Optional[Dict[str, Any]]:
    receipts = _directory(root / "receipts")
    if receipts is None:
        return None
    path = receipts / (_spec_id(spec) + ".json")
    if not os.path.lexists(str(path)):
        return None
    value = _read_receipt(path)
    expected_fields = {
        "schema",
        "spec",
        "expected_bytes",
        "observed_bytes",
        "official_sha1",
        "observed_sha1",
        "pinned_source_sha256",
        "local_sha256",
        "object_relpath",
        "verified",
        "queryable",
        "truth_state",
        "license_provenance",
        "claim_limit",
        "receipt_digest",
    }
    if (
        set(value) != expected_fields
        or value.get("schema") != ACQUISITION_RECEIPT_SCHEMA
        or value.get("spec") != spec.as_dict()
        or value.get("expected_bytes") != spec.expected_bytes
        or value.get("observed_bytes") != spec.expected_bytes
        or value.get("official_sha1") != spec.expected_sha1
        or value.get("pinned_source_sha256") != spec.expected_sha256
        or value.get("verified") is not True
        or value.get("queryable") is not True
        or value.get("truth_state") != "current_staged"
        or value.get("receipt_digest") != _receipt_digest(value)
        or value.get("claim_limit")
        != "verified_source_bytes_not_import_backup_restore_activation_or_lexical_truth"
    ):
        raise CurrentRefreshProjectionError(
            "acquisition_receipt_invalid", "current-refresh acquisition receipt is invalid"
        )
    digest = value.get("local_sha256")
    if not isinstance(digest, str) or HEX64_RE.fullmatch(digest) is None:
        raise CurrentRefreshProjectionError(
            "acquisition_receipt_invalid", "current-refresh acquisition digest is invalid"
        )
    expected_license = {
        "source_terms_url": "https://foundation.wikimedia.org/wiki/Policy:Terms_of_Use",
        "current_snapshot_relabelled_cc0": False,
        "redistribution_requires_separate_rights_gate": True,
        "synthetic_fixture": False,
    }
    expected_relpath = "objects/sha256/%s/%s" % (digest[:2], digest)
    if (
        value.get("license_provenance") != expected_license
        or value.get("object_relpath") != expected_relpath
        or (spec.expected_sha256 is not None and digest != spec.expected_sha256)
    ):
        raise CurrentRefreshProjectionError(
            "acquisition_receipt_invalid", "current-refresh acquisition custody drifted"
        )
    objects = _directory(root / "objects", required=True)
    assert objects is not None
    sha_root = _directory(objects / "sha256", required=True)
    assert sha_root is not None
    prefix = _directory(sha_root / digest[:2], required=True)
    assert prefix is not None
    total, observed_sha1, observed_sha256 = _hash_regular(prefix / digest)
    if (
        total != spec.expected_bytes
        or observed_sha256 != digest
        or value.get("observed_sha1") != observed_sha1
        or (spec.expected_sha1 is not None and observed_sha1 != spec.expected_sha1)
    ):
        raise CurrentRefreshProjectionError(
            "acquisition_object_invalid", "current-refresh acquired bytes do not verify"
        )
    return value


def _partial_bytes(root: Path, spec: AcquisitionSpec) -> int:
    partials = _directory(root / "partials")
    if partials is None:
        return 0
    path = partials / (_spec_id(spec) + ".partial")
    partial_receipt = path.with_suffix(".partial.json")
    receipt_bytes: Optional[int] = None
    if os.path.lexists(str(partial_receipt)):
        value = _read_receipt(partial_receipt)
        receipt_bytes = value.get("observed_bytes")
        if (
            set(value)
            != {
                "schema",
                "spec",
                "observed_bytes",
                "observed_sha1",
                "observed_sha256",
                "verified",
                "queryable",
                "truth_state",
                "receipt_digest",
            }
            or value.get("schema") != PARTIAL_RECEIPT_SCHEMA
            or value.get("spec") != spec.as_dict()
            or isinstance(receipt_bytes, bool)
            or not isinstance(receipt_bytes, int)
            or receipt_bytes < 0
            or receipt_bytes > spec.expected_bytes
            or not isinstance(value.get("observed_sha1"), str)
            or HEX40_RE.fullmatch(value["observed_sha1"]) is None
            or not isinstance(value.get("observed_sha256"), str)
            or HEX64_RE.fullmatch(value["observed_sha256"]) is None
            or value.get("verified") is not False
            or value.get("queryable") is not False
            or value.get("truth_state") != "partial"
            or value.get("receipt_digest") != _receipt_digest(value)
        ):
            raise CurrentRefreshProjectionError(
                "acquisition_partial_invalid", "current-refresh partial receipt is invalid"
            )
    size = _regular_size(path)
    # A completed acquisition can move the partial between the receipt read and
    # this stat.  The next projection will observe its finalized receipt.
    if size is None:
        return 0
    if size < 0 or size > spec.expected_bytes or (
        receipt_bytes is not None and receipt_bytes > size
    ):
        raise CurrentRefreshProjectionError(
            "acquisition_partial_invalid", "current-refresh partial byte length is invalid"
        )
    # During resume the immutable prior receipt is a verified lower bound while
    # the single-link partial file grows.  Its current safe size is volatile
    # progress, not verified/queryable custody.
    return size


def _acquisition(root: Path) -> Dict[str, Any]:
    specs = _specs()
    records: List[Dict[str, Any]] = []
    refresh_root = _directory(root / "wikidict-current-refresh")
    verified_bytes = 0
    partial_bytes = 0
    for spec in specs:
        receipt = None if refresh_root is None else _verified_receipt(refresh_root, spec)
        partial = 0 if refresh_root is None or receipt is not None else _partial_bytes(refresh_root, spec)
        if receipt is not None:
            state = "verified"
            local_bytes = spec.expected_bytes
            verified_bytes += spec.expected_bytes
        elif partial > 0:
            state = "partial"
            local_bytes = partial
            partial_bytes += partial
        else:
            state = "missing"
            local_bytes = 0
        records.append(
            {
                "language": spec.language,
                "table": spec.table,
                "expected_bytes": spec.expected_bytes,
                "local_bytes": local_bytes,
                "acquisition_state": state,
                "verified": state == "verified",
                "local_sha256": receipt.get("local_sha256") if receipt else None,
            }
        )
    expected_bytes = sum(spec.expected_bytes for spec in specs)
    verified = sum(item["verified"] for item in records)
    partial = sum(item["acquisition_state"] == "partial" for item in records)
    downloaded = verified_bytes + partial_bytes
    return {
        "expected_records": len(records),
        "verified_records": verified,
        "partial_records": partial,
        "missing_records": len(records) - verified - partial,
        "expected_bytes": expected_bytes,
        "verified_bytes": verified_bytes,
        "partial_bytes": partial_bytes,
        "downloaded_bytes": downloaded,
        "remaining_bytes": expected_bytes - downloaded,
        "verified_basis_points": (verified_bytes * 10_000) // expected_bytes,
        "download_basis_points": (downloaded * 10_000) // expected_bytes,
        "complete": verified == len(records),
        "verification_scope": "deep_sha1_sha256_local_object_recheck",
        "records": records,
    }


def _capacity_integer(value: Any, *, positive: bool = False) -> bool:
    return (
        not isinstance(value, bool)
        and isinstance(value, int)
        and value >= (1 if positive else 0)
    )


def _validate_capacity(
    value: Mapping[str, Any], filename: str, root: Path
) -> Tuple[datetime, Dict[str, Any]]:
    measured = _parse_capacity_timestamp(value.get("measured_at"))
    expires = _parse_capacity_timestamp(value.get("expires_at"))
    digest = value.get("receipt_digest")
    peak = sum(
        EXPECTED_BUDGETS[key]
        for key in (
            "selected_compressed_artifacts_max_bytes",
            "staging_temp_max_bytes",
            "final_index_max_bytes",
            "backup_bundle_and_working_headroom_max_bytes",
        )
    )
    required = peak + EXPECTED_BUDGETS["operating_reserve_bytes"]
    ok = value.get("ok")
    total = value.get("volume_total_bytes")
    immediate = value.get("immediately_free_bytes")
    important = value.get("important_usage_available_bytes")
    reclaimable = value.get("estimated_reclaimable_bytes")
    memory = value.get("physical_memory_bytes")
    cpus = value.get("logical_cpu_count")
    rss = value.get("current_process_max_rss_bytes")
    checks = value.get("checks")
    measurement = value.get("important_usage_measurement")
    components = value.get("peak_allocation_components")
    expected_components = {
        key: EXPECTED_BUDGETS[key]
        for key in (
            "selected_compressed_artifacts_max_bytes",
            "staging_temp_max_bytes",
            "final_index_max_bytes",
            "backup_bundle_and_working_headroom_max_bytes",
            "operating_reserve_bytes",
        )
    }
    numeric_contract = (
        _capacity_integer(total, positive=True)
        and _capacity_integer(immediate)
        and immediate <= total
        and (important is None or (_capacity_integer(important) and important >= immediate))
        and reclaimable
        == (None if important is None else max(0, important - immediate))
        and value.get("free_bytes") == immediate
        and (memory is None or _capacity_integer(memory, positive=True))
        and (cpus is None or _capacity_integer(cpus, positive=True))
        and (rss is None or _capacity_integer(rss))
        and _capacity_integer(value.get("filesystem_device"))
        and value.get("available_for_start_gate_bytes")
        == max(immediate, important or 0)
    )
    checks_contract = (
        isinstance(checks, Mapping)
        and set(checks) == _CAPACITY_CHECK_KEYS
        and all(isinstance(item, bool) for item in checks.values())
        and checks.get("selected_manifest_within_compressed_ceiling") is True
        and checks.get("current_free_space_at_or_above_start_gate")
        is (max(immediate, important or 0) >= required)
        and checks.get("immediately_free_space_preserves_untouched_reserve")
        is (immediate >= EXPECTED_BUDGETS["operating_reserve_bytes"])
        and checks.get("budget_arithmetic_matches_start_gate") is True
        and checks.get("physical_memory_measured") is (memory is not None)
        and checks.get("physical_memory_supports_process_ceiling")
        is (memory is not None and memory >= EXPECTED_BUDGETS["process_rss_max_bytes"])
        and checks.get("logical_cpu_count_measured") is (cpus is not None and cpus > 0)
        and checks.get("current_rss_below_process_ceiling")
        is (rss is not None and rss < EXPECTED_BUDGETS["process_rss_max_bytes"])
        and checks.get("io_chunk_bounded_by_process_ceiling") is True
    )
    if (
        set(value) != _CAPACITY_FIELDS
        or value.get("schema") != CAPACITY_SCHEMA
        or value.get("decision_id") != DECISION_ID
        or value.get("snapshot_date") != SNAPSHOT_DATE
        or value.get("append_only_observation") is not True
        or value.get("measurements_are_current_not_frozen_adr_facts") is not True
        or not isinstance(digest, str)
        or HEX64_RE.fullmatch(digest) is None
        or filename != "capacity-%s.json" % digest
        or digest != _capacity_receipt_digest(value)
        or measured is None
        or expires is None
        or expires <= measured
        or (expires - measured).total_seconds() > CAPACITY_RECEIPT_TTL_SECONDS
        or not isinstance(ok, bool)
        or not numeric_contract
        or not checks_contract
        or ok is not all(checks.values())
        or value.get("result")
        != ("capacity_ready_for_attempt_only" if ok else "capacity_blocked")
        or value.get("capacity_blocked") is not (not ok)
        or value.get("budgets") != EXPECTED_BUDGETS
        or components != expected_components
        or value.get("derived_peak_allocation_bytes") != peak
        or value.get("derived_start_gate_bytes") != required
        or value.get("build_peak_bytes") != peak
        or value.get("untouched_reserve_bytes")
        != EXPECTED_BUDGETS["operating_reserve_bytes"]
        or value.get("receipt_ttl_seconds") != CAPACITY_RECEIPT_TTL_SECONDS
        or value.get("capacity_basis")
        != (
            "macos_important_usage_with_immediate_reserve"
            if important is not None
            else "immediately_free_conservative_fallback"
        )
        or not isinstance(measurement, Mapping)
        or set(measurement) != {"status", "provider"}
        or not isinstance(measurement.get("status"), str)
        or (
            measurement.get("provider") is not None
            and not isinstance(measurement.get("provider"), str)
        )
        or value.get("truth_state") != "partial"
        or value.get("claim_limit")
        != "capacity_permission_only_not_fetch_import_backup_or_activation_proof"
    ):
        raise CurrentRefreshProjectionError(
            "capacity_receipt_invalid", "current-refresh capacity receipt is invalid"
        )
    measured_path = value.get("measured_path")
    target_matches = (
        isinstance(measured_path, str)
        and Path(os.path.realpath(measured_path)) == root
        and value.get("filesystem_device") == int(root.stat().st_dev)
    )
    return measured, {**dict(value), "_target_matches_state_root": target_matches}


def _capacity(root: Path, now: datetime) -> Dict[str, Any]:
    refresh = _directory(root / "wikidict-current-refresh")
    receipt_root = None if refresh is None else _directory(refresh / "capacity-receipts")
    receipts: List[Tuple[datetime, Dict[str, Any]]] = []
    if receipt_root is not None:
        for path in _entries(receipt_root):
            if not path.name.startswith("capacity-") or not path.name.endswith(".json"):
                raise CurrentRefreshProjectionError(
                    "capacity_inventory_invalid", "capacity receipt inventory contains an unknown entry"
                )
            receipts.append(_validate_capacity(_read_receipt(path), path.name, root))
    if not receipts:
        return {
            "status": "missing",
            "receipt_state": "missing",
            "actionable": False,
            "ok": None,
            "result": "capacity_not_measured",
            "measured_at": None,
            "expires_at": None,
            "receipt_sha256": None,
            "volume_total_bytes": None,
            "immediately_free_bytes": None,
            "important_usage_available_bytes": None,
            "estimated_reclaimable_bytes": None,
            "build_peak_bytes": None,
            "untouched_reserve_bytes": None,
            "capacity_basis": None,
        }
    _measured, latest = max(receipts, key=lambda item: (item[0], item[1]["receipt_digest"]))
    expires = _parse_capacity_timestamp(latest["expires_at"])
    measured = _parse_capacity_timestamp(latest["measured_at"])
    assert expires is not None and measured is not None
    target_matches = latest.pop("_target_matches_state_root", False)
    live = measured <= now < expires
    receipt_state = (
        "wrong_target"
        if not target_matches
        else ("live" if live else ("not_yet_valid" if now < measured else "expired"))
    )
    actionable = target_matches and live and latest["ok"] is True
    return {
        "status": latest.get("result") if target_matches else "capacity_wrong_target",
        "receipt_state": receipt_state,
        "actionable": actionable,
        "ok": latest["ok"] if target_matches else False,
        "result": latest.get("result") if target_matches else "capacity_wrong_target",
        "measured_at": latest["measured_at"],
        "expires_at": latest["expires_at"],
        "receipt_sha256": latest["receipt_digest"],
        "volume_total_bytes": latest.get("volume_total_bytes"),
        "immediately_free_bytes": latest.get("immediately_free_bytes"),
        "important_usage_available_bytes": latest.get("important_usage_available_bytes"),
        "estimated_reclaimable_bytes": latest.get("estimated_reclaimable_bytes"),
        "build_peak_bytes": latest.get("build_peak_bytes"),
        "untouched_reserve_bytes": latest.get("untouched_reserve_bytes"),
        "capacity_basis": latest.get("capacity_basis"),
    }


def _registration(
    root: Path,
    snapshot_id: str,
    *,
    snapshot_receipt: Optional[Mapping[str, Any]] = None,
    snapshot_dir: Optional[Path] = None,
) -> Dict[str, Any]:
    lineage_root = _directory(root / "wikidict-lineage")
    private_root = (
        None if lineage_root is None else _directory(lineage_root / "registrations")
    )
    receipt_root = _directory(root / "receipts")
    public_root = None if receipt_root is None else _directory(receipt_root / "diff")
    key = _lineage_sha(snapshot_id)
    private = (
        root / "wikidict-lineage" / "registrations" / (key + ".json")
        if private_root is None
        else private_root / (key + ".json")
    )
    public = (
        root / "receipts" / "diff" / ("snapshot-" + key + ".json")
        if public_root is None
        else public_root / ("snapshot-" + key + ".json")
    )
    private_present = os.path.lexists(str(private))
    public_present = os.path.lexists(str(public))
    if not private_present and not public_present:
        return {"state": "missing", "verified": False, "receipt_sha256": None}
    if private_present != public_present:
        return {"state": "recovery_required", "verified": False, "receipt_sha256": None}
    private_value = _read_receipt(private)
    public_value = _read_receipt(public)
    if private_value != public_value:
        raise CurrentRefreshProjectionError(
            "snapshot_registration_conflict", "snapshot registration copies disagree"
        )
    value = private_value
    locator = value.get("provider_locator")
    expected_fields = {
        "schema",
        "snapshot_id",
        "snapshot_kind",
        "provider_locator",
        "provider_receipt_sha256",
        "provider_content_sha256",
        "row_count",
        "coverage_sha256",
        "registered_at",
        "immutable",
        "production_current_claimed",
        "receipt_sha256",
    }
    if (
        set(value) != expected_fields
        or value.get("schema") != LINEAGE_REGISTRATION_SCHEMA
        or value.get("receipt_sha256") != _lineage_receipt_sha(value)
        or value.get("snapshot_id") != snapshot_id
        or value.get("snapshot_kind") not in {"legacy_slice", "current_staged"}
        or value.get("immutable") is not True
        or value.get("production_current_claimed") is not False
        or not isinstance(locator, Mapping)
        or set(locator) != {"kind", "path"}
        or locator.get("kind") not in {"state_relative", "external_absolute"}
        or not isinstance(locator.get("path"), str)
        or not locator["path"]
        or not isinstance(value.get("provider_receipt_sha256"), str)
        or HEX64_RE.fullmatch(value["provider_receipt_sha256"]) is None
        or not isinstance(value.get("provider_content_sha256"), str)
        or HEX64_RE.fullmatch(value["provider_content_sha256"]) is None
        or isinstance(value.get("row_count"), bool)
        or not isinstance(value.get("row_count"), int)
        or value["row_count"] < 0
        or not isinstance(value.get("coverage_sha256"), str)
        or HEX64_RE.fullmatch(value["coverage_sha256"]) is None
        or not isinstance(value.get("registered_at"), str)
    ):
        raise CurrentRefreshProjectionError(
            "snapshot_registration_invalid", "snapshot registration is invalid"
        )
    state = "self_digest_only"
    if snapshot_receipt is not None or snapshot_dir is not None:
        if snapshot_receipt is None or snapshot_dir is None:
            raise CurrentRefreshProjectionError(
                "snapshot_registration_invalid", "snapshot registration context is incomplete"
            )
        try:
            expected_locator = snapshot_dir.relative_to(root).as_posix()
        except ValueError as exc:
            raise CurrentRefreshProjectionError(
                "snapshot_registration_invalid", "snapshot provider is outside managed state"
            ) from exc
        if (
            value.get("snapshot_kind") != "current_staged"
            or locator != {"kind": "state_relative", "path": expected_locator}
            or value.get("provider_receipt_sha256")
            != snapshot_receipt.get("receipt_digest")
            or value.get("provider_content_sha256")
            != snapshot_receipt.get("semantic_digest")
            or value.get("row_count")
            != snapshot_receipt.get("counts", {}).get("directed_topic_edges")
        ):
            raise CurrentRefreshProjectionError(
                "snapshot_registration_invalid",
                "snapshot registration is not bound to its staged provider",
            )
        state = "metadata_bound_shallow"
    return {
        "state": state,
        "verified": False,
        "receipt_bound": True,
        "receipt_sha256": value["receipt_sha256"],
        "snapshot_kind": value["snapshot_kind"],
    }


def _snapshot_inventory(root: Path) -> Dict[str, Any]:
    refresh = _directory(root / "wikidict-current-refresh")
    snapshot_root = None
    if refresh is not None:
        snapshots = _directory(refresh / "snapshots")
        if snapshots is not None:
            snapshot_root = _directory(snapshots / "sha256")
    items: List[Dict[str, Any]] = []
    if snapshot_root is not None:
        for prefix in _entries(snapshot_root):
            if HEX64_RE.fullmatch(prefix.name + "0" * 62) is None or len(prefix.name) != 2:
                raise CurrentRefreshProjectionError(
                    "snapshot_inventory_invalid", "snapshot inventory prefix is invalid"
                )
            prefix_dir = _directory(prefix, required=True)
            assert prefix_dir is not None
            for directory in _entries(prefix_dir):
                if HEX64_RE.fullmatch(directory.name) is None or not directory.name.startswith(prefix.name):
                    raise CurrentRefreshProjectionError(
                        "snapshot_inventory_invalid", "snapshot content address is invalid"
                    )
                snapshot_dir = _directory(directory, required=True)
                assert snapshot_dir is not None
                receipt = _read_receipt(snapshot_dir / "receipt.json")
                try:
                    _validate_snapshot_receipt_contract(receipt)
                except CurrentRefreshError as exc:
                    raise CurrentRefreshProjectionError(exc.code, exc.message) from exc
                if receipt.get("semantic_digest") != directory.name:
                    raise CurrentRefreshProjectionError(
                        "snapshot_identity_invalid", "snapshot directory differs from its semantic digest"
                    )
                database_bytes = _regular_size(snapshot_dir / "graph.sqlite3")
                if database_bytes != receipt.get("database_bytes"):
                    raise CurrentRefreshProjectionError(
                        "snapshot_database_invalid", "snapshot database size differs from its receipt"
                    )
                registration = _registration(
                    root,
                    str(receipt["snapshot_id"]),
                    snapshot_receipt=receipt,
                    snapshot_dir=snapshot_dir,
                )
                items.append(
                    {
                        "snapshot_id": receipt["snapshot_id"],
                        "semantic_digest": receipt["semantic_digest"],
                        "snapshot_date": receipt["snapshot_date"],
                        "synthetic_fixture": receipt["synthetic_fixture"],
                        "truth_state": receipt["truth_state"],
                        "queryable_claimed": receipt["queryable"],
                        "database_bytes": receipt["database_bytes"],
                        "database_sha256": receipt["database_sha256"],
                        "receipt_sha256": receipt["receipt_digest"],
                        "directed_topic_edges": receipt["counts"]["directed_topic_edges"],
                        "registration": registration,
                        "inventory_verification": "receipt_and_content_address_and_size",
                        "deep_database_verification_performed": False,
                    }
                )
                if len(items) > MAX_INVENTORY_ENTRIES:
                    raise CurrentRefreshProjectionError(
                        "managed_inventory_oversize",
                        "current-refresh snapshot inventory exceeds its bound",
                    )
    stage_count = 0
    if refresh is not None:
        staging = _directory(refresh / "snapshot-staging")
        if staging is not None:
            for stage in _entries(staging):
                _directory(stage, required=True)
                stage_count += 1
    items.sort(key=lambda item: (item["snapshot_date"], item["semantic_digest"]))
    production = [item for item in items if item["synthetic_fixture"] is False]
    return {
        "count": len(items),
        "production_count": len(production),
        "synthetic_count": len(items) - len(production),
        "unsealed_stage_count": stage_count,
        "items": items,
        "claim_limit": "inventory_receipt_and_size_only_deep_database_verification_not_performed",
    }


def _validate_pointer(value: Mapping[str, Any]) -> Dict[str, Any]:
    snapshot_id = value.get("snapshot_id")
    if (
        value.get("schema") != LINEAGE_POINTER_SCHEMA
        or value.get("pointer_sha256") != _lineage_receipt_sha(value, "pointer_sha256")
        or value.get("reason_code") not in _LINEAGE_REASON_CODES
        or not isinstance(snapshot_id, str)
        or not snapshot_id
        or not isinstance(value.get("transition_id"), str)
        or not isinstance(value.get("activated_at"), str)
        or (
            value.get("previous_snapshot_id") is not None
            and not isinstance(value.get("previous_snapshot_id"), str)
        )
    ):
        raise CurrentRefreshProjectionError(
            "active_pointer_invalid", "active snapshot pointer is invalid"
        )
    try:
        proof = _validate_safety(value.get("safety_proof", {}), snapshot_id)
    except Exception as exc:
        raise CurrentRefreshProjectionError(
            "active_pointer_invalid", "active snapshot safety proof is invalid"
        ) from exc
    return {**dict(value), "safety_proof": proof}


def _lineage(root: Path, snapshots: Mapping[str, Any]) -> Dict[str, Any]:
    lineage_root = _directory(root / "wikidict-lineage")
    receipt_root = _directory(root / "receipts")
    diff_root = None if receipt_root is None else _directory(receipt_root / "diff")
    active_path = (
        root / "wikidict-lineage" / "active.json"
        if lineage_root is None
        else lineage_root / "active.json"
    )
    mirror_path = (
        root / "receipts" / "diff" / "active.json"
        if diff_root is None
        else diff_root / "active.json"
    )
    active_present = os.path.lexists(str(active_path))
    mirror_present = os.path.lexists(str(mirror_path))
    if not active_present and not mirror_present:
        return {
            "state": "absent",
            "active_snapshot_id": None,
            "previous_snapshot_id": None,
            "reason_code": None,
            "activated_at": None,
            "pointer_sha256": None,
            "active_registration_state": "missing",
            "previous_registration_state": "missing",
            "current_snapshot_active": False,
        }
    if active_present != mirror_present:
        return {
            "state": "recovery_required",
            "active_snapshot_id": None,
            "previous_snapshot_id": None,
            "reason_code": None,
            "activated_at": None,
            "pointer_sha256": None,
            "active_registration_state": "unknown",
            "previous_registration_state": "unknown",
            "current_snapshot_active": False,
        }
    active = _read_receipt(active_path)
    mirror = _read_receipt(mirror_path)
    if active != mirror:
        raise CurrentRefreshProjectionError(
            "active_pointer_conflict", "active snapshot pointer and mirror disagree"
        )
    pointer = _validate_pointer(active)
    snapshot_items = {
        item["snapshot_id"]: item
        for item in snapshots.get("items", [])
        if isinstance(item, Mapping) and isinstance(item.get("snapshot_id"), str)
    }
    active_item = snapshot_items.get(pointer["snapshot_id"])
    active_registration = (
        dict(active_item["registration"])
        if active_item is not None
        else _registration(root, pointer["snapshot_id"])
    )
    if (
        active_registration.get("receipt_bound") is not True
        or pointer["safety_proof"].get("registration_receipt_sha256")
        != active_registration.get("receipt_sha256")
    ):
        raise CurrentRefreshProjectionError(
            "active_pointer_unbound", "active pointer is not bound to a verified registration"
        )
    previous_id = pointer.get("previous_snapshot_id")
    previous_item = snapshot_items.get(previous_id) if isinstance(previous_id, str) else None
    if previous_item is not None:
        previous_registration = dict(previous_item["registration"])
    elif isinstance(previous_id, str) and previous_id:
        previous_registration = _registration(root, previous_id)
    else:
        previous_registration = {"state": "missing", "verified": False}
    current_ids = {
        item["snapshot_id"]
        for item in snapshots.get("items", [])
        if item.get("synthetic_fixture") is False
    }
    return {
        "state": "active",
        "active_snapshot_id": pointer["snapshot_id"],
        "previous_snapshot_id": previous_id,
        "reason_code": pointer["reason_code"],
        "activated_at": pointer["activated_at"],
        "pointer_sha256": pointer["pointer_sha256"],
        "active_registration_state": active_registration["state"],
        "previous_registration_state": previous_registration["state"],
        "current_snapshot_active": pointer["snapshot_id"] in current_ids,
        "backup_verified": pointer["safety_proof"]["backup_verified"],
        "offline_restore_drill_verified": pointer["safety_proof"][
            "offline_restore_drill_verified"
        ],
    }


def _capacity_reason(capacity: Mapping[str, Any]) -> Optional[str]:
    if capacity.get("receipt_state") == "missing":
        return "capacity_receipt_missing"
    if capacity.get("receipt_state") == "wrong_target":
        return "capacity_receipt_wrong_target"
    if capacity.get("receipt_state") == "expired":
        return "capacity_receipt_expired"
    if capacity.get("receipt_state") == "not_yet_valid":
        return "capacity_receipt_not_yet_valid"
    if capacity.get("ok") is not True:
        return "capacity_preflight_failed"
    return None


def _gate(status: str, reasons: Sequence[str]) -> Dict[str, Any]:
    values = sorted(set(reasons))
    return {
        "status": status,
        "ready": status in {"ready", "satisfied"},
        "reason_codes": values,
    }


def _gates(
    capacity: Mapping[str, Any],
    acquisition: Mapping[str, Any],
    snapshots: Mapping[str, Any],
    lineage: Mapping[str, Any],
) -> Dict[str, Any]:
    capacity_reason = _capacity_reason(capacity)
    if acquisition.get("complete") is True:
        acquire = _gate("satisfied", [])
    elif capacity_reason is None:
        acquire = _gate("ready", [])
    else:
        acquire = _gate("blocked", [capacity_reason])

    production = [
        item for item in snapshots.get("items", []) if item.get("synthetic_fixture") is False
    ]
    if production:
        build = _gate("blocked", ["staged_snapshot_deep_verification_required"])
    else:
        build_reasons: List[str] = []
        if acquisition.get("complete") is not True:
            build_reasons.append("acquisition_closure_incomplete")
        if capacity_reason is not None:
            build_reasons.append(capacity_reason)
        build = _gate("ready" if not build_reasons else "blocked", build_reasons)

    if lineage.get("current_snapshot_active") is True:
        activation = _gate("blocked", ["active_snapshot_deep_verification_required"])
    else:
        activation_reasons: List[str] = []
        if not production:
            activation_reasons.append("current_snapshot_not_staged")
        elif len(production) > 1:
            activation_reasons.append("snapshot_selection_required")
        else:
            registration = production[0].get("registration", {})
            if registration.get("receipt_bound") is not True:
                activation_reasons.append("snapshot_registration_required")
            activation_reasons.extend(
                [
                    "staged_snapshot_deep_verification_required",
                    "verified_full_data_backup_required",
                    "offline_restore_drill_required",
                ]
            )
        if lineage.get("state") == "recovery_required":
            activation_reasons.append("lineage_recovery_required")
        activation = _gate("blocked", activation_reasons)

    rollback_reasons: List[str] = []
    if lineage.get("state") != "active":
        rollback_reasons.append("active_snapshot_missing")
    elif not lineage.get("previous_snapshot_id"):
        rollback_reasons.append("previous_snapshot_missing")
    else:
        if lineage.get("previous_registration_state") == "missing":
            rollback_reasons.append("previous_snapshot_registration_missing")
        rollback_reasons.append("previous_snapshot_deep_verification_required")
        rollback_reasons.append("rollback_safety_proof_required")
    rollback = _gate("blocked" if rollback_reasons else "ready", rollback_reasons)
    return {
        "acquisition": acquire,
        "build": build,
        "activation": activation,
        "rollback": rollback,
    }


def project_current_refresh(
    state_root: Union[str, Path], *, at: Optional[datetime] = None
) -> Dict[str, Any]:
    """Return a verified projection without creating, repairing, or updating state."""

    root = _canonical_root(state_root)
    now = at or datetime.now(timezone.utc)
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    else:
        now = now.astimezone(timezone.utc)
    capacity = _capacity(root, now)
    acquisition = _acquisition(root)
    snapshots = _snapshot_inventory(root)
    lineage = _lineage(root, snapshots)
    gates = _gates(capacity, acquisition, snapshots, lineage)
    if snapshots.get("production_count", 0) > 0:
        truth = "current_staged"
    elif acquisition.get("verified_records", 0) or acquisition.get("partial_records", 0):
        truth = "partial"
    else:
        truth = "current_debt"
    basis = {
        "ok": True,
        "schema_version": STATUS_SCHEMA,
        "decision_id": DECISION_ID,
        "snapshot_date": SNAPSHOT_DATE,
        "truth_status": truth,
        "capacity": capacity,
        "acquisition": acquisition,
        "snapshots": snapshots,
        "lineage": lineage,
        "gates": gates,
        "network_used": False,
        "state_mutated": False,
        "read_only": True,
        "mutation_surfaces_exposed": False,
        "production_current_coverage_claimed": False,
        "lexical_equivalence_claimed": False,
        "accepted_for_teaching": False,
        "claim_limit": "local_current_refresh_custody_and_gate_projection_not_lexical_or_teaching_truth",
    }
    return {**basis, "status_sha256": _digest(basis)}


__all__ = [
    "CurrentRefreshProjectionError",
    "STATUS_SCHEMA",
    "project_current_refresh",
]
