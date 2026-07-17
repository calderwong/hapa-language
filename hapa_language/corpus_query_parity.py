"""Capacity-gated read-only production parity for legacy query providers.

The runner never opens its selected corpus through the owning ``CorpusStore``
initializer.  It regenerates the complete six-language seal through
``WikidictSliceProjector``, builds the existing v1 and compact-v2 query indexes
sequentially through ``LegacyQueryIndexBuilder``, traverses them only through
the bounded ``CorpusQueryCore`` surface, verifies a byte-restored provider, and
removes the exact temporary trees before publishing a path-redacted receipt.
"""

from __future__ import annotations

import argparse
import fcntl
import hashlib
import json
import os
import resource
import shutil
import stat
import sys
import time
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Mapping, Optional, Sequence, Tuple, Union

from .capacity_reservations import (
    CapacityReservation,
    CapacityReservationCoordinator,
    CapacityReservationError,
    capacity_control_root as canonical_capacity_control_root,
)
from .corpus import CorpusError, ReadOnlyCorpusStore
from .corpus_query import (
    MAX_QUERY_LIMIT,
    QUERY_BUILD_STRATEGY_LEGACY_VACUUM,
    QUERY_BUILD_STRATEGY_LOW_PEAK,
    QUERY_STORAGE_PROFILE_V1,
    QUERY_STORAGE_PROFILE_V2,
    CorpusQueryCore,
    CorpusQueryError,
    LegacyQueryIndexBuilder,
    legacy_query_index_directory,
    validate_slice_receipt,
)
from .events import canonical_json
from .exclusive_publication import (
    confirm_recoverable_publication,
    inspect_recoverable_publication,
)
from .wikidict_current_refresh import _important_usage_capacity
from .wikidict_slices import (
    SLICE_RECEIPT_SCHEMA,
    WikidictSliceError,
    WikidictSliceProjector,
    registry_from_catalog,
    validate_slice_registry,
)


PARITY_RECEIPT_SCHEMA = "hapa.language.wikidict-query-production-parity.v1"
PARITY_CAPACITY_SCHEMA = "hapa.language.wikidict-query-parity-capacity.v1"
PARITY_PROVIDER_SCHEMA = "hapa.language.wikidict-query-provider-scan.v1"
PARITY_CLEANUP_SCHEMA = "hapa.language.wikidict-query-parity-cleanup.v1"
REAL_SEAL_AUDIT_SCHEMA = "hapa.language.wikidict-six-language-real-seal-audit.v1"
DEFAULT_RESERVE_BYTES = 64 * 1024 * 1024 * 1024
CAPACITY_TTL_SECONDS = 300
JSON_MAX_BYTES = 32 * 1024 * 1024
CHUNK_BYTES = 1024 * 1024
SQLITE_TRANSIENT_COPY_MULTIPLIER = 3
SQLITE_LOW_PEAK_COPY_MULTIPLIER = 2
PARITY_ESTIMATE_HEADROOM_BYTES = 1024 * 1024 * 1024
_DIGEST_RE = __import__("re").compile(r"^[0-9a-f]{64}$")


class CorpusQueryParityError(RuntimeError):
    """A source, capacity, parity, restore, or cleanup gate failed closed."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


def _failure_code(error: BaseException) -> str:
    value = getattr(error, "code", None)
    return str(value) if isinstance(value, str) and value else type(error).__name__


def _translate_capacity_error(
    error: CapacityReservationError, *, code: Optional[str] = None
) -> CorpusQueryParityError:
    translated = CorpusQueryParityError(
        error.code if code is None else code, error.message
    )
    original_code = getattr(error, "original_error_code", None)
    if isinstance(original_code, str) and original_code:
        translated.original_error_code = original_code  # type: ignore[attr-defined]
    cleanup = getattr(error, "cleanup_evidence", None)
    if isinstance(cleanup, Mapping):
        translated.cleanup_evidence = dict(cleanup)  # type: ignore[attr-defined]
    return translated


def _raise_cleanup_failure(
    code: str,
    message: str,
    original: BaseException,
    cleanup: BaseException,
) -> None:
    error = CorpusQueryParityError(
        code,
        "%s; original_error=%s; cleanup_error=%s"
        % (message, _failure_code(original), _failure_code(cleanup)),
    )
    error.original_error_code = _failure_code(original)  # type: ignore[attr-defined]
    error.cleanup_evidence = {  # type: ignore[attr-defined]
        "status": "failed",
        "cleanup_error": _failure_code(cleanup),
    }
    raise error from original


def _fail(code: str, message: str) -> None:
    raise CorpusQueryParityError(code, message)


def _path_identity(path: Path, *, kind: str) -> Tuple[int, int]:
    try:
        details = path.lstat()
    except FileNotFoundError as exc:
        raise CorpusQueryParityError(
            "publication_ownership_missing",
            "%s path is unavailable" % kind,
        ) from exc
    expected_mode = stat.S_ISDIR if kind == "directory" else stat.S_ISREG
    if stat.S_ISLNK(details.st_mode) or not expected_mode(details.st_mode):
        _fail(
            "publication_ownership_unsafe",
            "%s path is not a real owned object" % kind,
        )
    return (int(details.st_dev), int(details.st_ino))


def _require_path_identity(
    path: Path,
    expected: Tuple[int, int],
    *,
    kind: str,
    code: str,
) -> None:
    if _path_identity(path, kind=kind) != expected:
        _fail(
            code,
            "%s path identity differs from this attempt" % kind,
        )


def _digest_json(value: Any) -> str:
    return hashlib.sha256(canonical_json(value).encode("utf-8")).hexdigest()


def _receipt(value: Mapping[str, Any]) -> Dict[str, Any]:
    basis = dict(value)
    return {**basis, "receipt_sha256": _digest_json(basis)}


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _timestamp(value: datetime) -> str:
    return value.astimezone(timezone.utc).isoformat(timespec="milliseconds").replace(
        "+00:00", "Z"
    )


def _open_regular(path: Path) -> Tuple[int, os.stat_result]:
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_CLOEXEC", 0)
    try:
        descriptor = os.open(str(path), flags)
    except OSError as exc:
        raise CorpusQueryParityError("unsafe_file", "selected file is unavailable") from exc
    details = os.fstat(descriptor)
    if (
        not stat.S_ISREG(details.st_mode)
        or details.st_nlink != 1
        or (hasattr(os, "geteuid") and details.st_uid != os.geteuid())
    ):
        os.close(descriptor)
        _fail("unsafe_file", "selected files must be owner-held single-link regular files")
    return descriptor, details


def _file_hash(path: Path) -> Tuple[int, str]:
    descriptor, details = _open_regular(path)
    digest = hashlib.sha256()
    length = 0
    try:
        while True:
            chunk = os.read(descriptor, CHUNK_BYTES)
            if not chunk:
                break
            digest.update(chunk)
            length += len(chunk)
        after = os.fstat(descriptor)
    finally:
        os.close(descriptor)
    if (
        length != details.st_size
        or (
            details.st_dev,
            details.st_ino,
            details.st_size,
            getattr(details, "st_mtime_ns", int(details.st_mtime * 1e9)),
            getattr(details, "st_ctime_ns", int(details.st_ctime * 1e9)),
        )
        != (
            after.st_dev,
            after.st_ino,
            after.st_size,
            getattr(after, "st_mtime_ns", int(after.st_mtime * 1e9)),
            getattr(after, "st_ctime_ns", int(after.st_ctime * 1e9)),
        )
    ):
        _fail("file_changed", "selected file changed while it was scanned")
    return length, digest.hexdigest()


def _reject_pairs(pairs: List[Tuple[str, Any]]) -> Dict[str, Any]:
    result: Dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            _fail("json_duplicate_key", "selected JSON contains a duplicate key")
        result[key] = value
    return result


def _reject_constant(_value: str) -> None:
    raise ValueError("non-finite JSON number")


def _read_json(
    path: Path, *, recover_publication_alias: bool = False
) -> Tuple[Dict[str, Any], Dict[str, Any]]:
    publication = None
    if recover_publication_alias:
        try:
            recovery_details = path.lstat()
        except OSError:
            recovery_details = None
        if (
            recovery_details is not None
            and stat.S_ISREG(recovery_details.st_mode)
            and recovery_details.st_nlink == 1
        ):
            recover_publication_alias = False
    if recover_publication_alias:
        publication = inspect_recoverable_publication(
            path,
            stage_prefix=".receipt-stage-",
            maximum_bytes=JSON_MAX_BYTES,
            fail=_fail,
            unsafe_code="unsafe_file",
            tamper_code="receipt_publication_tampered",
            oversize_code="json_too_large",
        )
        raw = bytearray(publication.raw)
    else:
        descriptor, details = _open_regular(path)
        raw = bytearray()
        try:
            while True:
                chunk = os.read(descriptor, CHUNK_BYTES)
                if not chunk:
                    break
                raw.extend(chunk)
                if len(raw) > JSON_MAX_BYTES:
                    _fail("json_too_large", "selected JSON exceeds its byte ceiling")
            after = os.fstat(descriptor)
        finally:
            os.close(descriptor)
        if (
            len(raw) != details.st_size
            or (
                details.st_dev,
                details.st_ino,
                details.st_size,
                getattr(details, "st_mtime_ns", int(details.st_mtime * 1e9)),
                getattr(details, "st_ctime_ns", int(details.st_ctime * 1e9)),
            )
            != (
                after.st_dev,
                after.st_ino,
                after.st_size,
                getattr(after, "st_mtime_ns", int(after.st_mtime * 1e9)),
                getattr(after, "st_ctime_ns", int(after.st_ctime * 1e9)),
            )
        ):
            _fail("file_changed", "selected JSON changed while it was read")
    try:
        value = json.loads(
            bytes(raw).decode("utf-8"),
            object_pairs_hook=_reject_pairs,
            parse_constant=_reject_constant,
        )
    except (UnicodeError, ValueError, json.JSONDecodeError) as exc:
        raise CorpusQueryParityError("json_invalid", "selected JSON is invalid") from exc
    if not isinstance(value, dict):
        _fail("json_invalid", "selected JSON must be an object")
    if publication is not None:
        if bytes(raw) != (canonical_json(value) + "\n").encode("utf-8"):
            _fail(
                "receipt_publication_tampered",
                "recoverable receipt publication is not canonical",
            )
        confirm_recoverable_publication(
            publication,
            stage_prefix=".receipt-stage-",
            fail=_fail,
            unsafe_code="unsafe_file",
            tamper_code="receipt_publication_tampered",
        )
    return value, {
        "logical_bytes": len(raw),
        "sha256": hashlib.sha256(raw).hexdigest(),
        "single_link_regular_file": (
            publication is None or publication.alias is None
        ),
        "path_disclosed": False,
    }


def _write_receipt_payload(descriptor: int, raw: bytes) -> None:
    view = memoryview(raw)
    while view:
        written = os.write(descriptor, view)
        if written <= 0:
            _fail("write_stalled", "receipt write stalled")
        view = view[written:]


def _fsync_receipt_file(descriptor: int) -> None:
    os.fsync(descriptor)


def _fsync_receipt_directory(path: Path) -> None:
    flags = (
        os.O_RDONLY
        | getattr(os, "O_DIRECTORY", 0)
        | getattr(os, "O_NOFOLLOW", 0)
        | getattr(os, "O_CLOEXEC", 0)
    )
    descriptor = os.open(str(path), flags)
    try:
        details = os.fstat(descriptor)
        if not stat.S_ISDIR(details.st_mode):
            _fail("unsafe_output", "receipt parent is not a real directory")
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def _write_json_exclusive(
    path: Path, value: Mapping[str, Any]
) -> Tuple[int, int]:
    raw = (canonical_json(value) + "\n").encode("utf-8")
    if len(raw) > JSON_MAX_BYTES:
        _fail("json_too_large", "receipt exceeds its byte ceiling")
    temporary = path.parent / (".receipt-stage-" + uuid.uuid4().hex)
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
    descriptor = -1
    identity: Optional[Tuple[int, int]] = None
    published = False
    try:
        descriptor = os.open(str(temporary), flags, 0o600)
        opened = os.fstat(descriptor)
        if (
            not stat.S_ISREG(opened.st_mode)
            or opened.st_nlink != 1
            or (hasattr(os, "geteuid") and opened.st_uid != os.geteuid())
        ):
            _fail("unsafe_file", "receipt stage is not an owner-held regular file")
        identity = (int(opened.st_dev), int(opened.st_ino))
        _write_receipt_payload(descriptor, raw)
        _fsync_receipt_file(descriptor)
        os.close(descriptor)
        descriptor = -1
        os.link(str(temporary), str(path), follow_symlinks=False)
        published = True
        final = path.lstat()
        if identity != (int(final.st_dev), int(final.st_ino)):
            _fail(
                "receipt_publication_identity_drift",
                "published receipt identity differs from its durable stage",
            )
        _fsync_receipt_directory(path.parent)
        temporary.unlink()
        _fsync_receipt_directory(path.parent)
        assert identity is not None
        return identity
    except BaseException as original:
        cleanup_error: Optional[BaseException] = None
        if descriptor >= 0:
            try:
                os.close(descriptor)
            except BaseException as cleanup:
                cleanup_error = cleanup
            descriptor = -1
        for candidate, attempt_owned in (
            (path, published),
            (temporary, True),
        ):
            if not attempt_owned:
                continue
            try:
                details = candidate.lstat()
            except FileNotFoundError:
                continue
            try:
                if identity != (int(details.st_dev), int(details.st_ino)):
                    _fail(
                        "receipt_publication_cleanup_refused",
                        "receipt cleanup identity differs from this attempt",
                    )
                candidate.unlink()
                if candidate.exists() or candidate.is_symlink():
                    _fail(
                        "receipt_publication_cleanup_incomplete",
                        "attempt-owned receipt path remains",
                    )
            except BaseException as cleanup:
                if cleanup_error is None:
                    cleanup_error = cleanup
        try:
            _fsync_receipt_directory(path.parent)
        except BaseException as cleanup:
            if cleanup_error is None:
                cleanup_error = cleanup
        if cleanup_error is not None:
            _raise_cleanup_failure(
                "receipt_publication_cleanup_failed",
                "exclusive receipt publication did not roll back exactly",
                original,
                cleanup_error,
            )
        raise


def _real_directory(path: Path) -> os.stat_result:
    try:
        details = path.lstat()
    except FileNotFoundError as exc:
        raise CorpusQueryParityError("directory_missing", "selected directory is absent") from exc
    if (
        stat.S_ISLNK(details.st_mode)
        or not stat.S_ISDIR(details.st_mode)
        or (hasattr(os, "geteuid") and details.st_uid != os.geteuid())
    ):
        _fail("unsafe_directory", "selected directories must be real and owner-held")
    return details


def _canonical_directory(value: Union[str, Path]) -> Path:
    requested = Path(os.path.abspath(os.fspath(Path(value).expanduser())))
    _real_directory(requested)
    return Path(os.path.realpath(str(requested)))


def _inside(path: Path, parent: Path) -> bool:
    try:
        path.resolve(strict=False).relative_to(parent.resolve(strict=False))
        return True
    except ValueError:
        return False


def _capacity_receipt(
    root: Path,
    *,
    phase: str,
    build_peak_bytes: int,
    untouched_reserve_bytes: int,
) -> Dict[str, Any]:
    if (
        not isinstance(build_peak_bytes, int)
        or isinstance(build_peak_bytes, bool)
        or build_peak_bytes < 0
        or not isinstance(untouched_reserve_bytes, int)
        or isinstance(untouched_reserve_bytes, bool)
        or untouched_reserve_bytes < 0
    ):
        _fail("capacity_budget_invalid", "capacity budgets must be nonnegative integers")
    usage = shutil.disk_usage(str(root))
    important, important_status = _important_usage_capacity(root)
    if important is not None and important < usage.free:
        important = None
        important_status = {
            **important_status,
            "status": "measurement_inconsistent_below_immediate_free",
        }
    available = max(usage.free, important if important is not None else 0)
    required = build_peak_bytes + untouched_reserve_bytes
    ok = usage.free >= untouched_reserve_bytes and available >= required
    measured = _utc_now()
    basis = {
        "schema": PARITY_CAPACITY_SCHEMA,
        "phase": phase,
        "append_only_observation": True,
        "filesystem_device": int(os.stat(str(root)).st_dev),
        "volume_total_bytes": int(usage.total),
        "immediately_free_bytes": int(usage.free),
        "important_usage_available_bytes": important,
        "estimated_reclaimable_bytes": (
            max(0, important - usage.free) if important is not None else None
        ),
        "important_usage_measurement": important_status,
        "build_peak_bytes": build_peak_bytes,
        "untouched_reserve_bytes": untouched_reserve_bytes,
        "required_free_bytes": required,
        "available_for_start_bytes": available,
        "capacity_basis": (
            "macos_important_usage_with_immediate_reserve"
            if important is not None
            else "immediately_free_conservative_fallback"
        ),
        "measured_at": _timestamp(measured),
        "expires_at": _timestamp(measured + timedelta(seconds=CAPACITY_TTL_SECONDS)),
        "receipt_ttl_seconds": CAPACITY_TTL_SECONDS,
        "ok": ok,
        "result": "capacity_ready_for_attempt_only" if ok else "capacity_blocked",
        "claim_limit": "capacity_permission_only_not_build_or_parity_proof",
    }
    return _receipt(basis)


def _require_capacity(value: Mapping[str, Any]) -> None:
    if value.get("ok") is not True:
        _fail("capacity_blocked", "the selected output volume does not preserve peak plus reserve")


def _rss_bytes(value: int) -> int:
    return int(value) if sys.platform == "darwin" else int(value) * 1024


def _resource_start() -> Tuple[float, resource.struct_rusage]:
    return time.monotonic(), resource.getrusage(resource.RUSAGE_SELF)


def _resource_finish(
    started: Tuple[float, resource.struct_rusage], *, name: str, rows: int
) -> Dict[str, Any]:
    before_time, before = started
    after = resource.getrusage(resource.RUSAGE_SELF)
    basis = {
        "schema": "hapa.language.wikidict-query-managed-scan-resource.v1",
        "operation": name,
        "duration_milliseconds": int(round((time.monotonic() - before_time) * 1000)),
        "user_cpu_milliseconds": int(round((after.ru_utime - before.ru_utime) * 1000)),
        "system_cpu_milliseconds": int(round((after.ru_stime - before.ru_stime) * 1000)),
        "process_max_rss_bytes": _rss_bytes(int(after.ru_maxrss)),
        "rows": rows,
        "network_required": False,
    }
    return _receipt(basis)


def _authority_recipe(
    source: ReadOnlyCorpusStore,
    authority: Mapping[str, Any],
    acquisition: Mapping[str, Any],
) -> Tuple[str, str]:
    if authority.get("schema_version") == SLICE_RECEIPT_SCHEMA:
        selected = validate_slice_receipt(authority)
        identity = selected["stable_content"]["source_identity"]
        return str(identity["import_run_id"]), str(identity["qa_run_id"])
    if authority.get("schema_version") != REAL_SEAL_AUDIT_SCHEMA:
        _fail("seal_authority_invalid", "seal authority is neither a full seal nor the reviewed real audit")
    expected_source = authority.get("source")
    if not isinstance(expected_source, Mapping):
        _fail("seal_authority_invalid", "real seal audit source authority is absent")
    receipt_digest = acquisition.get("receipt_digest")
    connection = source.connect()
    try:
        imports = list(
            connection.execute(
                "SELECT import_run_id FROM import_authorities "
                "WHERE acquisition_receipt_sha256=? AND snapshot_id=? ORDER BY import_run_id",
                (receipt_digest, expected_source.get("snapshot_id")),
            )
        )
        if len(imports) != 1:
            _fail("seal_recipe_ambiguous", "exact acquisition authority does not select one import")
        import_run_id = str(imports[0][0])
        qa_rows = list(
            connection.execute(
                "SELECT qa_run_id,receipt_sha256 FROM wikidict_qa_runs "
                "WHERE import_run_id=? ORDER BY qa_run_id",
                (import_run_id,),
            )
        )
        matching = [
            row for row in qa_rows
            if row[1] == expected_source.get("qa_receipt_sha256")
        ]
        if len(matching) != 1:
            _fail("seal_recipe_ambiguous", "reviewed QA authority does not select one QA run")
        return import_run_id, str(matching[0][0])
    finally:
        connection.close()


def _verify_seal_authority(
    regenerated: Mapping[str, Any], authority: Mapping[str, Any]
) -> Dict[str, Any]:
    sealed = validate_slice_receipt(regenerated)
    if authority.get("schema_version") == SLICE_RECEIPT_SCHEMA:
        expected = validate_slice_receipt(authority)
        if sealed != expected:
            _fail("seal_mismatch", "regenerated full slice seal differs from selected authority")
        mode = "exact_full_receipt_match"
    else:
        summary = authority.get("seal")
        source = authority.get("source")
        global_qa = authority.get("global_qa")
        if (
            not isinstance(summary, Mapping)
            or not isinstance(source, Mapping)
            or not isinstance(global_qa, Mapping)
        ):
            _fail("seal_authority_invalid", "reviewed seal summary is incomplete")
        stable = sealed["stable_content"]
        observed = {
            "projection_id": sealed["projection_id"],
            "receipt_sha256": sealed["receipt_sha256"],
            "stable_content_sha256": sealed["stable_content_sha256"],
            "custody_receipt_sha256": sealed["custody_receipt_sha256"],
            "registry_sha256": stable["registry"]["registry_sha256"],
            "coverage_sha256": stable["topology"]["coverage_sha256"],
            "fixtures_sha256": stable["offline_fixtures"]["fixtures_sha256"],
            "status": sealed["status"],
        }
        expected = {key: summary.get(key) for key in observed}
        source_identity = stable["source_identity"]
        source_matches = (
            source_identity.get("snapshot_id") == source.get("snapshot_id")
            and source_identity.get("import_digest") == source.get("import_digest")
            and source_identity.get("qa_facts_sha256")
            == global_qa.get("facts_sha256")
        )
        if observed != expected or not source_matches:
            _fail("seal_mismatch", "regenerated seal differs from reviewed audit authority")
        mode = "reviewed_summary_and_source_match"
    return {
        "verification_mode": mode,
        "projection_id": sealed["projection_id"],
        "receipt_sha256": sealed["receipt_sha256"],
        "stable_content_sha256": sealed["stable_content_sha256"],
        "custody_receipt_sha256": sealed["custody_receipt_sha256"],
        "row_count": sealed["stable_content"]["inventory_summary"]["physical_row_count"],
        "accepted_for_teaching": False,
        "lexical_equivalence_claimed": False,
    }


def _paged_digest(
    fetch: Callable[[Optional[str]], Mapping[str, Any]], *, label: str
) -> Dict[str, Any]:
    digest = hashlib.sha256()
    pages = 0
    rows = 0
    cursor: Optional[str] = None
    seen = set()
    while True:
        page = dict(fetch(cursor))
        if (
            page.get("bounded") is not True
            or page.get("network_required") is not False
            or page.get("lexical_equivalence_claimed") is not False
            or page.get("accepted_for_teaching") is not False
            or not isinstance(page.get("items"), list)
            or len(page["items"]) > MAX_QUERY_LIMIT
            or page.get("count") != len(page["items"])
        ):
            _fail("query_boundary_weakened", "%s page weakened its bounded truth contract" % label)
        pages += 1
        for item in page["items"]:
            raw = canonical_json(item).encode("utf-8")
            digest.update(len(raw).to_bytes(8, "big"))
            digest.update(raw)
            rows += 1
        next_cursor = page.get("next_cursor")
        if next_cursor is None:
            break
        if not isinstance(next_cursor, str) or next_cursor in seen or next_cursor == cursor:
            _fail("cursor_nonprogress", "%s cursor did not make deterministic progress" % label)
        seen.add(next_cursor)
        cursor = next_cursor
    return {"rows": rows, "pages": pages, "items_sha256": digest.hexdigest()}


def _provider_report(
    directory: Path,
    seal: Mapping[str, Any],
    *,
    page_limit: int,
) -> Dict[str, Any]:
    started = _resource_start()
    core = CorpusQueryCore(directory)
    snapshot = core.legacy.snapshot_id
    try:
        scan = _paged_digest(
            lambda cursor: core.scan(snapshot, limit=page_limit, cursor=cursor),
            label="full_scan",
        )
        if scan["rows"] != core.legacy.receipt["row_count"]:
            _fail("full_scan_incomplete", "bounded scan did not traverse every provider row")
        fixtures = seal["stable_content"]["offline_fixtures"]
        exact: Dict[str, Any] = {}
        prefix: Dict[str, Any] = {}
        neighborhood: Dict[str, Any] = {}
        for item in fixtures["exact"]:
            language = str(item["language"])
            raw = bytes.fromhex(str(item["query_utf8_hex"]))
            exact[language] = _paged_digest(
                lambda cursor, language=language, raw=raw: core.exact_title(
                    snapshot, language, raw, limit=page_limit, cursor=cursor
                ),
                label="exact:%s" % language,
            )
            neighborhood[language] = _paged_digest(
                lambda cursor, language=language, raw=raw: core.neighborhood(
                    snapshot, language, raw, limit=page_limit, cursor=cursor
                ),
                label="neighborhood:%s" % language,
            )
        for item in fixtures["prefix"]:
            language = str(item["language"])
            raw = bytes.fromhex(str(item["prefix_utf8_hex"]))
            prefix[language] = _paged_digest(
                lambda cursor, language=language, raw=raw: core.prefix_title(
                    snapshot, language, raw, limit=page_limit, cursor=cursor
                ),
                label="prefix:%s" % language,
            )
        pairs: Dict[str, Any] = {}
        reciprocal: Dict[str, Any] = {}
        for item in fixtures["directions"]:
            if item.get("result_status") != "available_legacy_title_alignment":
                continue
            source = str(item["source_language"])
            target = str(item["target_language"])
            key = source + ">" + target
            pairs[key] = _paged_digest(
                lambda cursor, source=source, target=target: core.pair(
                    snapshot, source, target, limit=page_limit, cursor=cursor
                ),
                label="pair:%s" % key,
            )
            seed = bytes.fromhex(str(item["expected"]["source_text_utf8_hex"]))
            reciprocal[key] = _paged_digest(
                lambda cursor, source=source, target=target, seed=seed: core.reciprocal(
                    snapshot,
                    source,
                    target,
                    seed,
                    limit=page_limit,
                    cursor=cursor,
                ),
                label="reciprocal:%s" % key,
            )
        languages = list(seal["stable_content"]["registry"]["languages"])
        cycle_seed = bytes.fromhex(str(fixtures["exact"][0]["query_utf8_hex"]))
        cycle = _paged_digest(
            lambda cursor: core.cycle(
                snapshot,
                languages[: min(3, len(languages))],
                cycle_seed,
                limit=page_limit,
                cursor=cursor,
            ),
            label="cycle",
        )
        coverage = core.coverage(snapshot)
        health = core.health(snapshot)
        plans = core.query_plan_audit()
        if health.get("ok") is not True or plans.get("ok") is not True:
            _fail("provider_health_failed", "provider health or query-plan audit failed")
        semantic = {
            "schema": PARITY_PROVIDER_SCHEMA,
            "snapshot_id": snapshot,
            "row_count": core.legacy.receipt["row_count"],
            "index_content_sha256": core.legacy.receipt["index_content_sha256"],
            "full_scan": scan,
            "exact": exact,
            "prefix": prefix,
            "pairs": pairs,
            "neighborhood": neighborhood,
            "reciprocal": reciprocal,
            "cycle": cycle,
            "coverage": coverage,
            "health": health,
            "query_plans": plans,
            "bounded_page_limit": page_limit,
            "full_traversal_completed": True,
            "network_required": False,
            "lexical_equivalence_claimed": False,
            "accepted_for_teaching": False,
        }
        semantic["provider_report_sha256"] = _digest_json(semantic)
        semantic["resource_receipt"] = _resource_finish(
            started, name="bounded_provider_traversal", rows=int(scan["rows"])
        )
        return semantic
    finally:
        core.close()


def _copy_restored_provider(
    source: Path,
    target: Path,
    *,
    progress: Optional[Callable[[], None]] = None,
) -> Dict[str, Any]:
    if target.exists() or target.is_symlink():
        _fail("restore_target_exists", "restored provider target already exists")
    target.mkdir(mode=0o700)
    members = []
    for name in ("index.sqlite3", "receipt.json"):
        source_path = source / name
        target_path = target / name
        before_bytes, before_sha = _file_hash(source_path)
        source_descriptor, _details = _open_regular(source_path)
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
        target_descriptor = -1
        try:
            target_descriptor = os.open(str(target_path), flags, 0o600)
            while True:
                chunk = os.read(source_descriptor, CHUNK_BYTES)
                if not chunk:
                    break
                view = memoryview(chunk)
                while view:
                    written = os.write(target_descriptor, view)
                    if written <= 0:
                        _fail("restore_copy_invalid", "restored provider copy stalled")
                    view = view[written:]
                if progress is not None:
                    progress()
            os.fsync(target_descriptor)
        finally:
            os.close(source_descriptor)
            if target_descriptor >= 0:
                os.close(target_descriptor)
        os.chmod(str(target_path), 0o600)
        after_bytes, after_sha = _file_hash(target_path)
        if (before_bytes, before_sha) != (after_bytes, after_sha):
            _fail("restore_copy_invalid", "restored provider bytes differ")
        members.append({"name": name, "bytes": after_bytes, "sha256": after_sha})
    identity_distinct = all(
        (
            os.stat(str(source / item["name"])).st_dev,
            os.stat(str(source / item["name"])).st_ino,
        )
        != (
            os.stat(str(target / item["name"])).st_dev,
            os.stat(str(target / item["name"])).st_ino,
        )
        for item in members
    )
    if not identity_distinct:
        _fail("restore_copy_invalid", "restored provider reused source file identity")
    return {
        "copy_method": "byte_copy",
        "file_identity_distinct": True,
        "members": members,
        "network_required": False,
    }


def _managed_allocations(root: Path) -> Dict[Tuple[int, int], int]:
    """Measure visible blocks owned by one parity workspace."""

    result: Dict[Tuple[int, int], int] = {}
    entries = 0
    for current, directories, files in os.walk(str(root), topdown=True, followlinks=False):
        directories.sort()
        files.sort()
        for name in directories:
            candidate = Path(current) / name
            details = candidate.lstat()
            entries += 1
            if entries > 10_000 or candidate.is_symlink() or not stat.S_ISDIR(details.st_mode):
                _fail("workspace_unsafe", "parity workspace contains an unsafe directory")
        for name in files:
            candidate = Path(current) / name
            details = candidate.lstat()
            entries += 1
            if (
                entries > 10_000
                or not stat.S_ISREG(details.st_mode)
                or details.st_nlink != 1
            ):
                _fail("workspace_unsafe", "parity workspace contains an unsafe file")
            result[(int(details.st_dev), int(details.st_ino))] = (
                int(getattr(details, "st_blocks", 0)) * 512
            )
    return result


def _writable_process_allocations(
    filesystem_device: int,
) -> Dict[Tuple[int, int], int]:
    """Measure writable FDs, including unlinked `etilqs_*` SQLite temps."""

    descriptor_root = Path("/proc/self/fd")
    if not descriptor_root.is_dir():
        descriptor_root = Path("/dev/fd")
    if not descriptor_root.is_dir():
        _fail(
            "operation_allocation_unavailable",
            "writable process file descriptors cannot be enumerated",
        )
    try:
        entries = list(descriptor_root.iterdir())
    except OSError as exc:
        raise CorpusQueryParityError(
            "operation_allocation_unavailable",
            "writable process file descriptors cannot be enumerated",
        ) from exc
    result: Dict[Tuple[int, int], int] = {}
    for entry in entries:
        try:
            descriptor = int(entry.name)
        except ValueError:
            continue
        try:
            flags = fcntl.fcntl(descriptor, fcntl.F_GETFL)
            details = os.fstat(descriptor)
        except OSError:
            continue
        if (
            (flags & os.O_ACCMODE) == os.O_RDONLY
            or not stat.S_ISREG(details.st_mode)
            or int(details.st_dev) != filesystem_device
        ):
            continue
        result[(int(details.st_dev), int(details.st_ino))] = (
            int(getattr(details, "st_blocks", 0)) * 512
        )
    return result


def _operation_owned_allocated_bytes(
    root: Path,
    filesystem_device: int,
    baseline_writable_files: Sequence[Tuple[int, int]],
) -> int:
    owned = _managed_allocations(root)
    baseline = set(baseline_writable_files)
    for identity, allocated in _writable_process_allocations(
        filesystem_device
    ).items():
        if identity not in baseline:
            owned[identity] = max(owned.get(identity, 0), allocated)
    return sum(owned.values())


def _require_operation_peak(
    root: Path,
    filesystem_device: int,
    baseline_writable_files: Sequence[Tuple[int, int]],
    peak_bytes: int,
) -> None:
    if (
        _operation_owned_allocated_bytes(
            root, filesystem_device, baseline_writable_files
        )
        > peak_bytes
    ):
        _fail(
            "capacity_estimate_exceeded",
            "parity-owned visible and unlinked SQLite allocations exceeded the reserved peak",
        )


def _walk_workspace(root: Path) -> List[Tuple[Path, os.stat_result]]:
    _real_directory(root)
    entries: List[Tuple[Path, os.stat_result]] = []
    for current, directories, files in os.walk(str(root), topdown=True, followlinks=False):
        directories.sort()
        files.sort()
        for name in directories + files:
            path = Path(current) / name
            details = path.lstat()
            if (
                stat.S_ISLNK(details.st_mode)
                or (not stat.S_ISDIR(details.st_mode) and not stat.S_ISREG(details.st_mode))
                or (stat.S_ISREG(details.st_mode) and details.st_nlink != 1)
                or (hasattr(os, "geteuid") and details.st_uid != os.geteuid())
            ):
                _fail("cleanup_refused", "workspace contains unsafe or unknown custody")
            entries.append((path, details))
    return entries


def _cleanup_workspace(
    root: Path,
    *,
    label: str,
    expected_identity: Optional[Tuple[int, int]] = None,
) -> Dict[str, Any]:
    if expected_identity is not None:
        _require_path_identity(
            root,
            expected_identity,
            kind="directory",
            code="cleanup_identity_drift",
        )
    entries = _walk_workspace(root)
    digest = hashlib.sha256()
    files = 0
    logical_bytes = 0
    for path, details in entries:
        relative = path.relative_to(root).as_posix()
        if stat.S_ISREG(details.st_mode):
            length, sha = _file_hash(path)
            row = {"path": relative, "bytes": length, "sha256": sha}
            files += 1
            logical_bytes += length
        else:
            row = {"path": relative, "directory": True}
        digest.update((canonical_json(row) + "\n").encode("utf-8"))
    shutil.rmtree(str(root))
    if root.exists() or root.is_symlink():
        _fail("cleanup_failed", "exact workspace remains after cleanup")
    basis = {
        "schema": PARITY_CLEANUP_SCHEMA,
        "workspace": label,
        "file_count": files,
        "logical_bytes": logical_bytes,
        "tree_sha256": digest.hexdigest(),
        "source_tree_deleted": False,
        "exact_target_absent": True,
    }
    return _receipt(basis)


def _run_profile(
    workspace: Path,
    source: ReadOnlyCorpusStore,
    seal: Mapping[str, Any],
    *,
    profile: str,
    build_strategy: str,
    peak_bytes: int,
    reserve_bytes: int,
    page_limit: int,
    capacity_lease: Optional[CapacityReservation] = None,
) -> Dict[str, Any]:
    phase = "baseline_v1" if profile == QUERY_STORAGE_PROFILE_V1 else "compact_v2"
    phase_root = workspace / phase
    phase_root.mkdir(mode=0o700)
    phase_identity = _path_identity(phase_root, kind="directory")
    phase_device = int(phase_root.stat().st_dev)
    baseline_writable_files = tuple(
        _writable_process_allocations(phase_device)
    )
    state = phase_root / "state"
    state.mkdir(mode=0o700)
    before = _capacity_receipt(
        workspace.parent,
        phase=phase + ":before_build",
        build_peak_bytes=peak_bytes,
        untouched_reserve_bytes=reserve_bytes,
    )
    _require_capacity(before)

    def progress() -> None:
        if capacity_lease is not None:
            try:
                capacity_lease.check()
            except CapacityReservationError as exc:
                raise _translate_capacity_error(exc) from exc
        _require_operation_peak(
            phase_root,
            phase_device,
            baseline_writable_files,
            peak_bytes,
        )

    progress()
    custody_before = source.assert_unchanged()
    started = _resource_start()
    receipt = LegacyQueryIndexBuilder(
        state,
        source,
        seal,
        storage_profile=profile,
        build_strategy=build_strategy,
        progress=progress,
    ).build()
    progress()
    build_resource = _resource_finish(
        started, name=phase + ":build", rows=int(receipt["row_count"])
    )
    custody_after = source.assert_unchanged()
    if custody_before != custody_after:
        _fail("source_changed", "read-only source custody changed during build")
    directory = legacy_query_index_directory(state, receipt)
    primary = _provider_report(directory, seal, page_limit=page_limit)
    before_restore = _capacity_receipt(
        workspace.parent,
        phase=phase + ":before_restore_copy",
        build_peak_bytes=int(receipt["database_bytes"]) + JSON_MAX_BYTES,
        untouched_reserve_bytes=reserve_bytes,
    )
    _require_capacity(before_restore)
    restored = phase_root / "restored-provider"
    restore_copy = _copy_restored_provider(directory, restored, progress=progress)
    progress()
    restored_report = _provider_report(restored, seal, page_limit=page_limit)
    if primary["provider_report_sha256"] != restored_report["provider_report_sha256"]:
        _fail("restored_provider_mismatch", "restored provider query digests differ")
    after = _capacity_receipt(
        workspace.parent,
        phase=phase + ":after_verification",
        build_peak_bytes=0,
        untouched_reserve_bytes=reserve_bytes,
    )
    _require_capacity(after)
    progress()
    report = {
        "profile": profile,
        "query_receipt_sha256": receipt["receipt_sha256"],
        "database_bytes": receipt["database_bytes"],
        "database_sha256": receipt["database_sha256"],
        "index_content_sha256": receipt["index_content_sha256"],
        "row_count": receipt["row_count"],
        "provider": primary,
        "restored_provider": {
            "copy": restore_copy,
            "provider_report_sha256": restored_report["provider_report_sha256"],
            "exact_digest_parity": True,
        },
        "capacity_observations": [before, before_restore, after],
        "build_resource_receipt": build_resource,
        "source_custody_unchanged": True,
        "production_active": False,
        "reserved_peak_bytes": peak_bytes,
        "peak_includes_sqlite_transient_copy_and_restore": (
            build_strategy == QUERY_BUILD_STRATEGY_LEGACY_VACUUM
        ),
    }
    if build_strategy == QUERY_BUILD_STRATEGY_LOW_PEAK:
        report.update(
            {
                "build_strategy": receipt["build_strategy"],
                "build_strategy_sha256": receipt[
                    "build_strategy_sha256"
                ],
                "full_database_vacuum_copy_created": False,
                "peak_floor_uses_source_database_proxy": True,
                "peak_floor_does_not_bound_index_sort_or_output_ratio": True,
                "operation_owned_overrun_guard_authoritative": True,
            }
        )
    cleanup = _cleanup_workspace(
        phase_root, label=phase, expected_identity=phase_identity
    )
    return {**report, "cleanup": cleanup}


def run_query_production_parity(
    *,
    source_state_root: Union[str, Path],
    source_database_path: Union[str, Path],
    output_root: Union[str, Path],
    acquisition_receipt_path: Union[str, Path],
    seal_authority_path: Union[str, Path],
    baseline_peak_bytes: int,
    compact_peak_bytes: int,
    catalog_path: Optional[Union[str, Path]] = None,
    registry_path: Optional[Union[str, Path]] = None,
    reserve_bytes: int = DEFAULT_RESERVE_BYTES,
    page_limit: int = MAX_QUERY_LIMIT,
    fixture_mode: bool = False,
    build_strategy: str = QUERY_BUILD_STRATEGY_LEGACY_VACUUM,
    capacity_control_root: Optional[Union[str, Path]] = None,
) -> Dict[str, Any]:
    """Run and seal a sequential v1/v2 query-provider parity rehearsal."""

    if not isinstance(fixture_mode, bool):
        _fail("fixture_mode_invalid", "fixture_mode must be a boolean")
    if build_strategy not in {
        QUERY_BUILD_STRATEGY_LEGACY_VACUUM,
        QUERY_BUILD_STRATEGY_LOW_PEAK,
    }:
        _fail("build_strategy_invalid", "query build strategy is invalid")
    if (catalog_path is None) == (registry_path is None):
        _fail("registry_selection_invalid", "select exactly one catalog or fixture registry")
    if registry_path is not None and fixture_mode is not True:
        _fail("registry_selection_invalid", "direct registries are fixture-only")
    for field, value in (
        ("baseline_peak_bytes", baseline_peak_bytes),
        ("compact_peak_bytes", compact_peak_bytes),
    ):
        if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
            _fail("capacity_budget_invalid", "%s must be a positive integer" % field)
    if (
        isinstance(reserve_bytes, bool)
        or not isinstance(reserve_bytes, int)
        or reserve_bytes < 0
    ):
        _fail("capacity_budget_invalid", "reserve_bytes must be a nonnegative integer")
    if fixture_mode is not True and reserve_bytes < DEFAULT_RESERVE_BYTES:
        _fail("reserve_below_protocol", "production parity preserves at least 64 GiB")
    if (
        not isinstance(page_limit, int)
        or isinstance(page_limit, bool)
        or not 1 <= page_limit <= MAX_QUERY_LIMIT
    ):
        _fail("page_limit_invalid", "page limit is outside the core response bound")
    source_root = _canonical_directory(source_state_root)
    selected_output = _canonical_directory(output_root)
    selected_capacity_control = canonical_capacity_control_root(
        capacity_control_root
    )
    database = Path(os.path.abspath(os.fspath(Path(source_database_path).expanduser())))
    acquisition_path = Path(
        os.path.abspath(os.fspath(Path(acquisition_receipt_path).expanduser()))
    )
    authority_path = Path(
        os.path.abspath(os.fspath(Path(seal_authority_path).expanduser()))
    )
    registry_authority_path = Path(
        os.path.abspath(
            os.fspath(Path(catalog_path if catalog_path is not None else registry_path).expanduser())  # type: ignore[arg-type]
        )
    )
    if _inside(selected_output, source_root) or _inside(source_root, selected_output):
        _fail("source_output_overlap", "source and output trees must be disjoint")
    if _inside(selected_capacity_control, source_root) or _inside(
        source_root, selected_capacity_control
    ):
        _fail(
            "capacity_control_immutable_source_overlap",
            "capacity coordination ledger cannot be written into immutable source custody",
        )
    if _inside(selected_capacity_control, selected_output) or _inside(
        selected_output, selected_capacity_control
    ):
        _fail(
            "capacity_control_output_overlap",
            "capacity coordination ledger and mutable parity output must be disjoint",
        )
    if _inside(selected_output, database.parent) or _inside(database, selected_output):
        _fail("source_output_overlap", "selected database and output trees must be disjoint")
    for label, selected_input in (
        ("database", database),
        ("acquisition_receipt", acquisition_path),
        ("seal_authority", authority_path),
        ("catalog_or_registry", registry_authority_path),
    ):
        if _inside(selected_capacity_control, selected_input) or _inside(
            selected_input, selected_capacity_control
        ):
            _fail(
                "capacity_control_input_overlap",
                "capacity coordination must be disjoint from the external %s input"
                % label,
            )
        if _inside(selected_input, selected_output):
            _fail(
                "source_output_overlap",
                "parity output contains the external %s input" % label,
            )
    acquisition, acquisition_file = _read_json(acquisition_path)
    authority, authority_file = _read_json(authority_path)
    if catalog_path is not None:
        catalog, registry_file = _read_json(registry_authority_path)
        registry = registry_from_catalog(catalog)
        registry_kind = "validated_source_catalog"
    else:
        registry_value, registry_file = _read_json(registry_authority_path)
        registry = validate_slice_registry(registry_value)
        registry_kind = "bounded_fixture_registry"
    operation_id = "hapa-language-query-parity-" + uuid.uuid4().hex
    workspace = selected_output / ("." + operation_id)
    if workspace.exists() or workspace.is_symlink():
        _fail("workspace_exists", "query parity workspace already exists")
    database_descriptor, database_details = _open_regular(database)
    os.close(database_descriptor)
    source_database_bytes = int(database_details.st_size)
    transient_copy_multiplier = (
        SQLITE_LOW_PEAK_COPY_MULTIPLIER
        if build_strategy == QUERY_BUILD_STRATEGY_LOW_PEAK
        else SQLITE_TRANSIENT_COPY_MULTIPLIER
    )
    derived_peak = (
        source_database_bytes * transient_copy_multiplier
        + PARITY_ESTIMATE_HEADROOM_BYTES
    )
    effective_baseline_peak = max(baseline_peak_bytes, derived_peak)
    effective_compact_peak = max(compact_peak_bytes, derived_peak)
    capacity_lease: Optional[CapacityReservation] = None
    try:
        capacity_lease = CapacityReservationCoordinator(
            selected_capacity_control,
            create_registry=True,
        ).acquire(
            target_path=selected_output,
            operation_id=operation_id,
            operation_type="corpus_query_parity",
            build_peak_bytes=max(effective_baseline_peak, effective_compact_peak),
            untouched_reserve_bytes=reserve_bytes,
            idempotency_key="query-parity:" + operation_id,
        )
        capacity_lease.start_auto_renew()
    except CapacityReservationError as exc:
        if capacity_lease is not None:
            try:
                capacity_lease.close()
            except CapacityReservationError:
                pass
        code = "capacity_blocked" if exc.code == "capacity_reservation_denied" else exc.code
        raise _translate_capacity_error(exc, code=code) from exc
    except Exception as exc:
        if capacity_lease is not None:
            try:
                capacity_lease.close()
            except CapacityReservationError:
                pass
        raise CorpusQueryParityError(
            "capacity_reservation_start_failed",
            "capacity reservation heartbeat could not start",
        ) from exc
    assert capacity_lease is not None
    receipts_root = selected_output / "query-parity-receipts"
    receipts_root_created = False
    receipts_root_identity: Optional[Tuple[int, int]] = None
    workspace_identity: Optional[Tuple[int, int]] = None
    published_receipts: List[Tuple[Path, Tuple[int, int]]] = []
    source: Optional[ReadOnlyCorpusStore] = None
    try:
        workspace.mkdir(mode=0o700)
        workspace_identity = _path_identity(workspace, kind="directory")
        if not receipts_root.exists() and not receipts_root.is_symlink():
            receipts_root.mkdir(mode=0o700)
            receipts_root_created = True
            receipts_root_identity = _path_identity(
                receipts_root, kind="directory"
            )
        _real_directory(receipts_root)
        source = ReadOnlyCorpusStore(source_root, database_path=database)
        source_before = source.assert_unchanged()
        import_run_id, qa_run_id = _authority_recipe(source, authority, acquisition)
        seal_started = _resource_start()
        regenerated = WikidictSliceProjector(source, registry).seal(
            import_run_id, qa_run_id, acquisition
        )
        seal_resource = _resource_finish(
            seal_started,
            name="full_slice_seal_regeneration",
            rows=int(regenerated["stable_content"]["inventory_summary"]["physical_row_count"]),
        )
        seal_verification = _verify_seal_authority(regenerated, authority)
        source_after_seal = source.assert_unchanged()
        if source_before != source_after_seal:
            _fail("source_changed", "source custody changed during full seal regeneration")
        seal_path = receipts_root / (
            "slice-seal-" + regenerated["receipt_sha256"] + ".json"
        )
        baseline = _run_profile(
            workspace,
            source,
            regenerated,
            profile=QUERY_STORAGE_PROFILE_V1,
            build_strategy=build_strategy,
            peak_bytes=effective_baseline_peak,
            reserve_bytes=reserve_bytes,
            page_limit=page_limit,
            capacity_lease=capacity_lease,
        )
        compact = _run_profile(
            workspace,
            source,
            regenerated,
            profile=QUERY_STORAGE_PROFILE_V2,
            build_strategy=build_strategy,
            peak_bytes=effective_compact_peak,
            reserve_bytes=reserve_bytes,
            page_limit=page_limit,
            capacity_lease=capacity_lease,
        )
        if (
            baseline["provider"]["provider_report_sha256"]
            != compact["provider"]["provider_report_sha256"]
        ):
            _fail("profile_parity_mismatch", "baseline and compact provider digests differ")
        source_after = source.assert_unchanged()
        if source_before != source_after:
            _fail("source_changed", "source custody changed during parity run")
        assert workspace_identity is not None
        workspace_cleanup = _cleanup_workspace(
            workspace,
            label="run_workspace",
            expected_identity=workspace_identity,
        )
        # Read-only source custody is finalized before any output receipt is
        # published.  A source-close failure therefore cannot leave a
        # successful-looking receipt after the operation reports failure.
        source.close()
        source = None
        if seal_path.exists():
            existing, _ = _read_json(
                seal_path, recover_publication_alias=True
            )
            if existing != regenerated:
                _fail("seal_receipt_conflict", "persisted regenerated seal conflicts")
        else:
            capacity_lease.check(force=True)
            identity = _write_json_exclusive(seal_path, regenerated)
            published_receipts.append((seal_path, identity))
            capacity_lease.check(force=True)
        basis = {
            "schema": PARITY_RECEIPT_SCHEMA,
            "operation_id": operation_id,
            "status": "passed",
            "fixture_mode": fixture_mode,
            "source": {
                "state_path_disclosed": False,
                "database_path_disclosed": False,
                "custody": source_after,
                "source_was_opened_immutable_read_only": True,
                "source_write_attempted": False,
            },
            "authorities": {
                "acquisition_receipt_file": acquisition_file,
                "seal_authority_file": authority_file,
                "registry_file": registry_file,
                "registry_kind": registry_kind,
            },
            "seal": {**seal_verification, "resource_receipt": seal_resource},
            "baseline": baseline,
            "compact": compact,
            "parity": {
                "baseline_compact_provider_reports_equal": True,
                "baseline_restored_provider_equal": True,
                "compact_restored_provider_equal": True,
                "full_cursor_traversal_completed": True,
                "query_plan_audit_passed": True,
                "production_activation_performed": False,
            },
            "cleanup": workspace_cleanup,
            "truth_boundary": {
                "title_alignment_is_lexical_equivalence": False,
                "lexical_absence_claimed": False,
                "accepted_for_teaching": False,
                "discovery_eligible_rows": 0,
                "production_scale_rehearsal_completed": fixture_mode is False,
                "production_deployment_claimed": False,
                "sidecars_are_rebuildable_not_canonical": True,
            },
            "capacity_reservation": {
                "reservation_receipt_sha256": capacity_lease.receipt[
                    "receipt_sha256"
                ],
                "caller_baseline_peak_bytes": baseline_peak_bytes,
                "caller_compact_peak_bytes": compact_peak_bytes,
                "source_database_bytes": source_database_bytes,
                "sqlite_transient_copy_multiplier": transient_copy_multiplier,
                "estimate_headroom_bytes": PARITY_ESTIMATE_HEADROOM_BYTES,
                "derived_peak_bytes": derived_peak,
                "effective_baseline_peak_bytes": effective_baseline_peak,
                "effective_compact_peak_bytes": effective_compact_peak,
                "caller_estimate_is_floor_not_authority": True,
                "continuous_reserve_remeasurement": True,
                "workspace_allocation_overrun_fails_closed": True,
                "registry_path_disclosed": False,
            },
        }
        if build_strategy == QUERY_BUILD_STRATEGY_LOW_PEAK:
            basis["capacity_reservation"].update(
                {
                    "build_strategy": QUERY_BUILD_STRATEGY_LOW_PEAK,
                    "full_database_vacuum_copy_assumed": False,
                    "derived_peak_is_guarded_floor_not_target_bound": True,
                    "index_sort_and_output_ratio_not_prebounded": True,
                }
            )
        final = _receipt(basis)
        receipt_path = receipts_root / (
            "query-parity-" + final["receipt_sha256"] + ".json"
        )
        if receipt_path.exists():
            existing, _ = _read_json(
                receipt_path, recover_publication_alias=True
            )
            if existing != final:
                _fail("parity_receipt_conflict", "persisted parity receipt conflicts")
        else:
            capacity_lease.check(force=True)
            identity = _write_json_exclusive(receipt_path, final)
            published_receipts.append((receipt_path, identity))
            capacity_lease.check(force=True)
        # Both names remain exactly reversible until the shared reservation
        # release is durable.  A close failure enters the exception rollback
        # below and removes only paths created by this operation.
        try:
            capacity_lease.close()
        except CapacityReservationError as exc:
            raise _translate_capacity_error(exc) from exc
        return {
            **final,
            "receipt_path": str(receipt_path),
            "regenerated_seal_path": str(seal_path),
        }
    except BaseException as original:
        cleanup_error: Optional[BaseException] = None
        for published, identity in reversed(published_receipts):
            try:
                if published.exists() or published.is_symlink():
                    _require_path_identity(
                        published,
                        identity,
                        kind="file",
                        code="publication_rollback_identity_drift",
                    )
                    published.unlink()
                if published.exists() or published.is_symlink():
                    raise CorpusQueryParityError(
                        "publication_rollback_incomplete",
                        "parity receipt remains after rollback",
                    )
            except BaseException as cleanup:
                if cleanup_error is None:
                    cleanup_error = cleanup
        if workspace.is_symlink():
            cleanup_error = cleanup_error or CorpusQueryParityError(
                "cleanup_refused", "failed-run workspace changed into a symbolic link"
            )
        elif workspace.exists():
            try:
                assert workspace_identity is not None
                _cleanup_workspace(
                    workspace,
                    label="failed_run_workspace",
                    expected_identity=workspace_identity,
                )
            except Exception as workspace_cleanup_error:
                if cleanup_error is None:
                    cleanup_error = workspace_cleanup_error
        if receipts_root_created and receipts_root.exists():
            try:
                assert receipts_root_identity is not None
                _require_path_identity(
                    receipts_root,
                    receipts_root_identity,
                    kind="directory",
                    code="receipt_root_cleanup_identity_drift",
                )
                _real_directory(receipts_root)
                if not any(receipts_root.iterdir()):
                    receipts_root.rmdir()
            except BaseException as root_cleanup_error:
                if cleanup_error is None:
                    cleanup_error = root_cleanup_error
        if cleanup_error is not None:
            _raise_cleanup_failure(
                "parity_publication_rollback_failed",
                "parity receipt publication could not be rolled back",
                original,
                cleanup_error,
            )
        raise
    finally:
        operation_error = sys.exc_info()[1]
        finalization_error: Optional[BaseException] = None
        if source is not None:
            try:
                source.close()
            except BaseException as cleanup:
                finalization_error = cleanup
        try:
            capacity_lease.close()
        except BaseException as cleanup:
            if finalization_error is None:
                finalization_error = cleanup
        if finalization_error is not None:
            if operation_error is None:
                if isinstance(finalization_error, CapacityReservationError):
                    raise CorpusQueryParityError(
                        finalization_error.code, finalization_error.message
                    ) from finalization_error
                raise finalization_error
            _raise_cleanup_failure(
                "capacity_release_cleanup_failed",
                "parity failure was followed by a finalization failure",
                operation_error,
                finalization_error,
            )


def _positive_int(value: str) -> int:
    parsed = int(value)
    if parsed <= 0:
        raise argparse.ArgumentTypeError("value must be positive")
    return parsed


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m hapa_language.corpus_query_parity",
        description="Run immutable legacy query-provider production parity",
    )
    parser.add_argument("--source-state-root", required=True)
    parser.add_argument("--source-database", required=True)
    parser.add_argument("--output-root", required=True)
    parser.add_argument("--catalog", required=True)
    parser.add_argument("--acquisition-receipt", required=True)
    parser.add_argument("--seal-authority", required=True)
    parser.add_argument("--baseline-peak-bytes", type=_positive_int, required=True)
    parser.add_argument("--compact-peak-bytes", type=_positive_int, required=True)
    parser.add_argument(
        "--build-strategy",
        choices=(
            QUERY_BUILD_STRATEGY_LEGACY_VACUUM,
            QUERY_BUILD_STRATEGY_LOW_PEAK,
        ),
        default=QUERY_BUILD_STRATEGY_LEGACY_VACUUM,
    )
    parser.add_argument("--reserve-bytes", type=_positive_int, default=DEFAULT_RESERVE_BYTES)
    parser.add_argument(
        "--capacity-control-root",
        "--capacity-registry-root",
        dest="capacity_control_root",
    )
    parser.add_argument("--page-limit", type=_positive_int, default=MAX_QUERY_LIMIT)
    args = parser.parse_args(argv)
    try:
        result = run_query_production_parity(
            source_state_root=args.source_state_root,
            source_database_path=args.source_database,
            output_root=args.output_root,
            catalog_path=args.catalog,
            acquisition_receipt_path=args.acquisition_receipt,
            seal_authority_path=args.seal_authority,
            baseline_peak_bytes=args.baseline_peak_bytes,
            compact_peak_bytes=args.compact_peak_bytes,
            build_strategy=args.build_strategy,
            reserve_bytes=args.reserve_bytes,
            page_limit=args.page_limit,
            capacity_control_root=args.capacity_control_root,
        )
    except (CorpusQueryParityError, CorpusQueryError, CorpusError, WikidictSliceError) as exc:
        print(canonical_json({"ok": False, "code": getattr(exc, "code", "corpus_error")}), file=sys.stderr)
        return 2
    print(
        canonical_json(
            {
                "ok": True,
                "receipt_path": result["receipt_path"],
                "receipt_sha256": result["receipt_sha256"],
            }
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())


__all__ = [
    "CorpusQueryParityError",
    "DEFAULT_RESERVE_BYTES",
    "PARITY_CAPACITY_SCHEMA",
    "PARITY_RECEIPT_SCHEMA",
    "run_query_production_parity",
]
