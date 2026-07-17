"""Truth-gated current WikiDict refresh acquisition and topic-graph builder.

The selected route is locked by ADR 0009.  It aligns exact Wikipedia title
bytes through a shared Wikidata QID; it does not assert translation,
expressibility, lexical sense, or suitability for a learning Card.

This module deliberately does not activate a snapshot.  It can measure the
current host, acquire exact dated artifacts into an owner-only content store,
stream their SQL tuples into an immutable staged SQLite snapshot, and query
that snapshot without network access.  Activation, backup, restore, and Card
promotion remain separate gates.
"""

import gzip
import fcntl
import hashlib
import io
import json
import os
import re
import resource
import shutil
import socket
import sqlite3
import stat
import sys
import time
import urllib.error
import urllib.request
import uuid
from dataclasses import dataclass
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, BinaryIO, Callable, Dict, Iterable, Iterator, List, Mapping, Optional, Sequence, Tuple, Union

from .capacity_reservations import (
    CapacityReservation,
    CapacityReservationCoordinator,
    CapacityReservationError,
    capacity_control_root as canonical_capacity_control_root,
)
from .constants import asset_root
from .events import canonical_json, utc_now
from .exclusive_publication import (
    confirm_recoverable_publication,
    inspect_recoverable_publication,
)


DECISION_SCHEMA = "hapa.wikidict-refresh-decision.v1"
DECISION_ID = "wikidict-refresh-20260701-page-pageprops-redirect-v1"
DECISION_CANONICAL_SHA256 = "3e95828980b9884cfd70f2730407c629273f7023bc6ace744928e9832a7c975c"
SELECTED_MANIFEST_SHA256 = "3594511d6571d268732d5ed69234d8ea83fbb4d5c132927c287d323081af1620"
SNAPSHOT_DATE = "20260701"
LANGUAGES = ("en", "it", "ja", "zh", "vi", "ko")
TABLES = ("page", "page_props", "redirect")
JOBS = {"page": "pagetable", "page_props": "pagepropstable", "redirect": "redirecttable"}
WIKIS = {language: language + "wiki" for language in LANGUAGES}
RELATION = "interwiki_title_alignment"
QID_ROLE = "external_topic_identity_not_lexical_sense"
MISSING_RELATION = "coverage_unknown"
FORBIDDEN_INFERENCES = (
    "translation_equivalent",
    "lexical_gap",
    "untranslatable",
    "inexpressible",
    "accepted_for_teaching",
)
TRUTH_STATES = frozenset(
    {
        "legacy_stale",
        "current_staged",
        "current_active",
        "partial",
        "quarantined",
        "rollback_active",
    }
)
MANIFEST_RECORDS = 18
MANIFEST_COMPRESSED_BYTES = 4_333_272_398
MAX_DECISION_BYTES = 2 * 1024 * 1024
MAX_RECEIPT_BYTES = 4 * 1024 * 1024
MAX_SQL_FIELD_BYTES = 4 * 1024 * 1024
MAX_SQL_FIELDS = 32
MAX_SQL_DDL_BYTES = 2 * 1024 * 1024
MAX_REDIRECT_HOPS = 8
SQLITE_APPLICATION_ID = 0x484C4352  # "HLCR"
SQLITE_USER_VERSION = 1
SQLITE_PROGRESS_OPCODES = 100_000
DEFAULT_CHUNK_BYTES = 1024 * 1024
ACQUISITION_RECEIPT_SCHEMA = "hapa.language.wikidict-current-artifact-receipt.v1"
PARTIAL_RECEIPT_SCHEMA = "hapa.language.wikidict-current-partial.v1"
SNAPSHOT_RECEIPT_SCHEMA = "hapa.language.wikidict-current-snapshot-receipt.v1"
CAPACITY_SCHEMA = "hapa.language.wikidict-current-capacity-preflight.v2"
CAPACITY_RECEIPT_TTL_SECONDS = 300
MANIFEST_SCHEMA = "hapa.language.wikidict-current-manifest.v1"
QID_RE = re.compile(br"Q[1-9][0-9]*\Z")
HEX40_RE = re.compile(r"[0-9a-f]{40}\Z")
HEX64_RE = re.compile(r"[0-9a-f]{64}\Z")
SAFE_KEY_RE = re.compile(r"[a-z0-9][a-z0-9._-]{0,159}\Z")
WIKIMEDIA_USER_AGENT = "HapaLanguage/0.1.0 (+https://github.com/calderwong)"

EXPECTED_BUDGETS = {
    "selected_compressed_artifacts_max_bytes": 8_589_934_592,
    "staging_temp_max_bytes": 25_769_803_776,
    "final_index_max_bytes": 34_359_738_368,
    "backup_bundle_and_working_headroom_max_bytes": 51_539_607_552,
    "operating_reserve_bytes": 68_719_476_736,
    "minimum_free_before_start_bytes": 188_978_561_024,
    "process_rss_max_bytes": 8_589_934_592,
    "io_chunk_max_bytes": 8_388_608,
    "fetch_max_seconds": 21_600,
    "transform_max_seconds": 43_200,
    "backup_max_seconds": 21_600,
    "end_to_end_max_seconds": 86_400,
}


class CurrentRefreshError(RuntimeError):
    """Stable, fail-closed error for the current refresh path."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__("%s: %s" % (code, message))
        self.code = code
        self.message = message


def _failure_code(error: BaseException) -> str:
    value = getattr(error, "code", None)
    return str(value) if isinstance(value, str) and value else type(error).__name__


def _translate_capacity_error(error: CapacityReservationError) -> CurrentRefreshError:
    """Preserve typed operation/cleanup evidence across the domain boundary."""

    translated = CurrentRefreshError(error.code, error.message)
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
    error = CurrentRefreshError(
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


def _path_identity(path: Path, *, kind: str) -> Tuple[int, int]:
    try:
        details = path.lstat()
    except FileNotFoundError as exc:
        raise CurrentRefreshError(
            "publication_ownership_missing",
            "%s path is unavailable" % kind,
        ) from exc
    expected_mode = stat.S_ISDIR if kind == "directory" else stat.S_ISREG
    if stat.S_ISLNK(details.st_mode) or not expected_mode(details.st_mode):
        raise CurrentRefreshError(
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
        raise CurrentRefreshError(
            code,
            "%s path identity differs from this attempt" % kind,
        )


def _strict_remove_stage(
    path: Path,
    *,
    original: Optional[BaseException] = None,
    expected_identity: Optional[Tuple[int, int]] = None,
) -> None:
    """Remove one builder-owned stage or fail with typed cleanup evidence."""

    try:
        details = path.lstat()
    except FileNotFoundError:
        return
    try:
        if stat.S_ISLNK(details.st_mode) or not stat.S_ISDIR(details.st_mode):
            raise CurrentRefreshError(
                "staging_cleanup_refused",
                "builder staging path is no longer a real directory",
            )
        if expected_identity is not None and (
            int(details.st_dev), int(details.st_ino)
        ) != expected_identity:
            raise CurrentRefreshError(
                "staging_cleanup_identity_drift",
                "builder staging path identity differs from this attempt",
            )
        shutil.rmtree(str(path))
        if path.exists() or path.is_symlink():
            raise CurrentRefreshError(
                "staging_cleanup_incomplete", "builder staging path remains"
            )
    except BaseException as cleanup:
        if original is not None:
            _raise_cleanup_failure(
                "staging_cleanup_failed",
                "builder failure cleanup did not complete",
                original,
                cleanup,
            )
        if isinstance(cleanup, CurrentRefreshError):
            raise
        raise CurrentRefreshError(
            "staging_cleanup_failed", "builder staging cleanup failed"
        ) from cleanup


def _rollback_file_publication(
    published: Path,
    staging: Path,
    original: BaseException,
    *,
    expected_identity: Tuple[int, int],
) -> None:
    """Reverse one same-device publication while preserving the root cause."""

    try:
        if not published.exists() and not published.is_symlink():
            raise CurrentRefreshError(
                "publication_rollback_missing", "published path is unavailable"
            )
        if staging.exists() or staging.is_symlink():
            raise CurrentRefreshError(
                "publication_rollback_conflict", "staging rollback path is occupied"
            )
        _require_path_identity(
            published,
            expected_identity,
            kind="directory",
            code="publication_rollback_identity_drift",
        )
        os.replace(str(published), str(staging))
    except BaseException as cleanup:
        _raise_cleanup_failure(
            "publication_rollback_failed",
            "current artifact publication could not be rolled back exactly",
            original,
            cleanup,
        )


def _strict_unlink_staging(path: Path) -> None:
    try:
        path.unlink()
    except FileNotFoundError:
        return
    except OSError as exc:
        raise CurrentRefreshError(
            "staging_cleanup_failed", "current artifact staging file was not removed"
        ) from exc
    if path.exists() or path.is_symlink():
        raise CurrentRefreshError(
            "staging_cleanup_incomplete", "current artifact staging file remains"
        )


def _sha256_bytes(value: bytes) -> str:
    return hashlib.sha256(value).hexdigest()


def _sha256_json(value: Any) -> str:
    return _sha256_bytes(canonical_json(value).encode("utf-8"))


def _receipt_digest(value: Mapping[str, Any]) -> str:
    return _sha256_json({key: item for key, item in value.items() if key != "receipt_digest"})


def _capacity_receipt_digest(value: Mapping[str, Any]) -> str:
    """Hash one immutable capacity observation, excluding locator metadata."""

    return _sha256_json(
        {
            key: item
            for key, item in value.items()
            if key not in {"receipt_digest", "receipt_path", "receipt_freshness"}
        }
    )


def _read_json(
    path: Path,
    maximum: int = MAX_RECEIPT_BYTES,
    *,
    recover_publication_alias: bool = False,
) -> Dict[str, Any]:
    if recover_publication_alias:
        try:
            recovery_details = path.lstat()
        except FileNotFoundError:
            raise CurrentRefreshError(
                "resource_missing", "required resource is missing: %s" % path
            )
        if stat.S_ISREG(recovery_details.st_mode) and recovery_details.st_nlink == 1:
            recover_publication_alias = False

    if recover_publication_alias:
        def fail(code: str, message: str) -> None:
            raise CurrentRefreshError(code, message)

        publication = inspect_recoverable_publication(
            path,
            stage_prefix=".receipt-stage-",
            maximum_bytes=maximum,
            fail=fail,
            unsafe_code="unsafe_resource",
            tamper_code="receipt_publication_tampered",
            oversize_code="resource_oversize",
        )
        raw = publication.raw
        try:
            value = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise CurrentRefreshError(
                "resource_invalid", "resource is not strict UTF-8 JSON"
            ) from exc
        if not isinstance(value, dict):
            raise CurrentRefreshError(
                "resource_invalid", "resource root must be an object"
            )
        if raw != (canonical_json(value) + "\n").encode("utf-8"):
            raise CurrentRefreshError(
                "receipt_publication_tampered",
                "recoverable receipt publication is not canonical",
            )
        confirm_recoverable_publication(
            publication,
            stage_prefix=".receipt-stage-",
            fail=fail,
            unsafe_code="unsafe_resource",
            tamper_code="receipt_publication_tampered",
        )
        return value

    try:
        details = path.lstat()
    except FileNotFoundError as exc:
        raise CurrentRefreshError("resource_missing", "required resource is missing: %s" % path) from exc
    if not stat.S_ISREG(details.st_mode) or details.st_nlink != 1:
        raise CurrentRefreshError("unsafe_resource", "resource must be a single-link regular file")
    if details.st_size > maximum:
        raise CurrentRefreshError("resource_oversize", "resource exceeds its byte ceiling")
    flags = os.O_RDONLY
    if hasattr(os, "O_NOFOLLOW"):
        flags |= os.O_NOFOLLOW
    descriptor = os.open(str(path), flags)
    try:
        chunks: List[bytes] = []
        total = 0
        while True:
            chunk = os.read(descriptor, min(DEFAULT_CHUNK_BYTES, maximum - total + 1))
            if not chunk:
                break
            total += len(chunk)
            if total > maximum:
                raise CurrentRefreshError("resource_oversize", "resource exceeds its byte ceiling")
            chunks.append(chunk)
    finally:
        os.close(descriptor)
    try:
        value = json.loads(b"".join(chunks).decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise CurrentRefreshError("resource_invalid", "resource is not strict UTF-8 JSON") from exc
    if not isinstance(value, dict):
        raise CurrentRefreshError("resource_invalid", "resource root must be an object")
    return value


def _decision_path(path: Optional[Union[str, Path]]) -> Path:
    return Path(path) if path is not None else asset_root("docs") / "adr" / "wikidict-refresh-decision.v1.json"


def load_refresh_decision(path: Optional[Union[str, Path]] = None) -> Dict[str, Any]:
    """Load and verify the complete canonical ADR 0009 machine lock."""

    value = _read_json(_decision_path(path), MAX_DECISION_BYTES)
    if _sha256_json(value) != DECISION_CANONICAL_SHA256:
        raise CurrentRefreshError("decision_lock_drift", "ADR 0009 machine lock canonical digest changed")
    if value.get("schema") != DECISION_SCHEMA or value.get("decision_id") != DECISION_ID:
        raise CurrentRefreshError("decision_lock_invalid", "machine lock identity is invalid")
    if value.get("snapshot_date") != SNAPSHOT_DATE or value.get("languages") != list(LANGUAGES):
        raise CurrentRefreshError("decision_lock_invalid", "machine lock date or language closure is invalid")
    if value.get("selected_route") != "six_wikipedia_page_page_props_redirect":
        raise CurrentRefreshError("decision_lock_invalid", "selected route is invalid")
    expected_truth = {
        "relation": RELATION,
        "qid_role": QID_ROLE,
        "missing_relation": MISSING_RELATION,
        "forbidden_inferences": list(FORBIDDEN_INFERENCES),
    }
    if value.get("truth_boundary") != expected_truth:
        raise CurrentRefreshError("decision_lock_invalid", "truth boundary drifted")
    capacity = value.get("capacity_preflight")
    if not isinstance(capacity, Mapping) or capacity.get("budgets") != EXPECTED_BUDGETS:
        raise CurrentRefreshError("decision_lock_invalid", "capacity budgets drifted")
    policy = value.get("acquisition_policy")
    expected_policy = {
        "require_common_dated_snapshot": True,
        "require_dump_job_done": True,
        "require_exact_url": True,
        "require_exact_bytes": True,
        "require_official_sha1": True,
        "compute_and_pin_local_sha256_before_publish": True,
        "allow_latest_url": False,
        "allow_in_place_activation": False,
        "partial_objects_queryable": False,
    }
    if policy != expected_policy:
        raise CurrentRefreshError("decision_lock_invalid", "acquisition policy drifted")
    _validated_artifact_rows(value)
    _validated_dumpstatus_rows(value)
    return value


def _validated_artifact_rows(decision: Mapping[str, Any]) -> List[Dict[str, Any]]:
    raw = decision.get("selected_artifacts")
    manifest = decision.get("selected_manifest")
    fields = {
        "language",
        "wiki",
        "table",
        "job",
        "filename",
        "url",
        "bytes",
        "official_sha1",
        "local_sha256",
    }
    if not isinstance(raw, list) or len(raw) != MANIFEST_RECORDS:
        raise CurrentRefreshError("manifest_invalid", "selected manifest must contain exactly 18 records")
    rows: List[Dict[str, Any]] = []
    combinations = set()
    for item in raw:
        if not isinstance(item, Mapping) or set(item) != fields:
            raise CurrentRefreshError("manifest_invalid", "selected artifact record fields are closed")
        row = dict(item)
        language = row["language"]
        table = row["table"]
        if language not in LANGUAGES or table not in TABLES:
            raise CurrentRefreshError("manifest_invalid", "selected artifact is outside the closed route")
        key = (language, table)
        if key in combinations:
            raise CurrentRefreshError("manifest_invalid", "selected artifact combination is duplicated")
        combinations.add(key)
        wiki = WIKIS[language]
        filename = "%s-%s-%s.sql.gz" % (wiki, SNAPSHOT_DATE, table)
        url = "https://dumps.wikimedia.org/%s/%s/%s" % (wiki, SNAPSHOT_DATE, filename)
        if row["wiki"] != wiki or row["job"] != JOBS[table] or row["filename"] != filename:
            raise CurrentRefreshError("manifest_invalid", "selected artifact identity drifted")
        if row["url"] != url or "/latest/" in row["url"]:
            raise CurrentRefreshError("manifest_invalid", "selected artifact URL is not the exact dated URL")
        if isinstance(row["bytes"], bool) or not isinstance(row["bytes"], int) or row["bytes"] <= 0:
            raise CurrentRefreshError("manifest_invalid", "selected artifact byte length is invalid")
        if not isinstance(row["official_sha1"], str) or HEX40_RE.fullmatch(row["official_sha1"]) is None:
            raise CurrentRefreshError("manifest_invalid", "selected artifact official SHA-1 is invalid")
        if row["local_sha256"] is not None:
            raise CurrentRefreshError("manifest_invalid", "unacquired local SHA-256 must remain null in the lock")
        rows.append(row)
    if combinations != {(language, table) for language in LANGUAGES for table in TABLES}:
        raise CurrentRefreshError("manifest_invalid", "selected artifact closure is incomplete")
    ordered = sorted(rows, key=lambda row: (row["language"], row["table"]))
    digest = _sha256_json(ordered)
    if (
        not isinstance(manifest, Mapping)
        or manifest.get("record_count") != MANIFEST_RECORDS
        or manifest.get("compressed_bytes") != MANIFEST_COMPRESSED_BYTES
        or manifest.get("records_sha256") != SELECTED_MANIFEST_SHA256
        or digest != SELECTED_MANIFEST_SHA256
        or sum(row["bytes"] for row in rows) != MANIFEST_COMPRESSED_BYTES
    ):
        raise CurrentRefreshError("manifest_invalid", "selected manifest totals or digest do not verify")
    return ordered


def _validated_dumpstatus_rows(decision: Mapping[str, Any]) -> List[Dict[str, Any]]:
    raw = decision.get("dumpstatus_manifests")
    fields = {"language", "wiki", "url", "observed_bytes", "observed_sha256"}
    if not isinstance(raw, list) or len(raw) != len(LANGUAGES):
        raise CurrentRefreshError("dumpstatus_manifest_invalid", "six dumpstatus records are required")
    rows: List[Dict[str, Any]] = []
    seen = set()
    for item in raw:
        if not isinstance(item, Mapping) or set(item) != fields:
            raise CurrentRefreshError("dumpstatus_manifest_invalid", "dumpstatus record fields are closed")
        row = dict(item)
        language = row["language"]
        if language not in LANGUAGES or language in seen:
            raise CurrentRefreshError("dumpstatus_manifest_invalid", "dumpstatus language closure is invalid")
        seen.add(language)
        wiki = WIKIS[language]
        expected_url = "https://dumps.wikimedia.org/%s/%s/dumpstatus.json" % (wiki, SNAPSHOT_DATE)
        if row["wiki"] != wiki or row["url"] != expected_url or "/latest/" in row["url"]:
            raise CurrentRefreshError("dumpstatus_manifest_invalid", "dumpstatus dated URL drifted")
        if isinstance(row["observed_bytes"], bool) or not isinstance(row["observed_bytes"], int) or row["observed_bytes"] <= 0:
            raise CurrentRefreshError("dumpstatus_manifest_invalid", "dumpstatus byte length is invalid")
        if not isinstance(row["observed_sha256"], str) or HEX64_RE.fullmatch(row["observed_sha256"]) is None:
            raise CurrentRefreshError("dumpstatus_manifest_invalid", "dumpstatus digest is invalid")
        rows.append(row)
    return sorted(rows, key=lambda row: row["language"])


def locked_manifest(path: Optional[Union[str, Path]] = None) -> Dict[str, Any]:
    """Return the exact closed production manifest without implying acquisition."""

    decision = load_refresh_decision(path)
    value = {
        "schema": MANIFEST_SCHEMA,
        "decision_id": DECISION_ID,
        "snapshot_date": SNAPSHOT_DATE,
        "languages": list(LANGUAGES),
        "tables": list(TABLES),
        "record_count": MANIFEST_RECORDS,
        "compressed_bytes": MANIFEST_COMPRESSED_BYTES,
        "records_sha256": SELECTED_MANIFEST_SHA256,
        "artifacts": _validated_artifact_rows(decision),
        "dumpstatus_manifests": _validated_dumpstatus_rows(decision),
        "truth_state": "partial",
        "acquisition_truth": "locked_metadata_only_no_production_artifact_bytes_claimed",
    }
    value["manifest_receipt_digest"] = _sha256_json(value)
    return value


def _canonical_state_root(value: Union[str, Path], *, create: bool) -> Path:
    raw = os.path.abspath(os.fspath(Path(value).expanduser()))
    if raw == os.path.sep:
        raise CurrentRefreshError("unsafe_state_root", "state root cannot be the filesystem root")
    try:
        details = os.lstat(raw)
    except FileNotFoundError:
        details = None
    if details is not None and stat.S_ISLNK(details.st_mode):
        raise CurrentRefreshError("unsafe_state_root", "state root cannot be a symbolic link")
    path = Path(os.path.realpath(os.path.dirname(raw))) / os.path.basename(raw)
    if create:
        path.mkdir(mode=0o700, parents=True, exist_ok=True)
    if not path.exists() or not path.is_dir() or path.is_symlink():
        raise CurrentRefreshError("unsafe_state_root", "state root must be a real directory")
    os.chmod(str(path), 0o700)
    return path


def _inside(path: Path, parent: Path) -> bool:
    try:
        path.resolve(strict=False).relative_to(parent.resolve(strict=False))
        return True
    except ValueError:
        return False


def _private_directory(path: Path) -> Path:
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    details = path.lstat()
    if not stat.S_ISDIR(details.st_mode) or path.is_symlink():
        raise CurrentRefreshError("unsafe_managed_path", "managed path must be a real directory")
    os.chmod(str(path), 0o700)
    return path


def _physical_memory_bytes() -> Optional[int]:
    try:
        pages = os.sysconf("SC_PHYS_PAGES")
        page_size = os.sysconf("SC_PAGE_SIZE")
    except (AttributeError, OSError, ValueError):
        return None
    if isinstance(pages, int) and isinstance(page_size, int) and pages > 0 and page_size > 0:
        return pages * page_size
    return None


def _current_rss_bytes() -> Optional[int]:
    try:
        value = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    except (ValueError, OSError):
        return None
    if not isinstance(value, (int, float)) or value < 0:
        return None
    # Darwin reports bytes; Linux and the BSDs commonly report KiB.
    if sys.platform == "darwin":
        return int(value)
    return int(value) * 1024


def _capacity_window() -> Tuple[str, str]:
    measured = datetime.now(timezone.utc)
    expires = measured + timedelta(seconds=CAPACITY_RECEIPT_TTL_SECONDS)

    def render(value: datetime) -> str:
        return value.isoformat(timespec="milliseconds").replace("+00:00", "Z")

    return render(measured), render(expires)


def _parse_capacity_timestamp(value: Any) -> Optional[datetime]:
    if not isinstance(value, str) or not value.endswith("Z"):
        return None
    try:
        parsed = datetime.fromisoformat(value[:-1] + "+00:00")
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return None
    return parsed.astimezone(timezone.utc)


def capacity_receipt_is_live(
    receipt: Mapping[str, Any], *, at: Optional[datetime] = None
) -> bool:
    """Return whether a verified v2 capacity observation is still actionable."""

    if not isinstance(receipt, Mapping) or receipt.get("schema") != CAPACITY_SCHEMA:
        return False
    if receipt.get("append_only_observation") is not True:
        return False
    if receipt.get("receipt_digest") != _capacity_receipt_digest(receipt):
        return False
    measured = _parse_capacity_timestamp(receipt.get("measured_at"))
    expires = _parse_capacity_timestamp(receipt.get("expires_at"))
    if measured is None or expires is None:
        return False
    if expires <= measured or (expires - measured).total_seconds() > CAPACITY_RECEIPT_TTL_SECONDS:
        return False
    current = at or datetime.now(timezone.utc)
    if current.tzinfo is None:
        current = current.replace(tzinfo=timezone.utc)
    else:
        current = current.astimezone(timezone.utc)
    return measured <= current < expires


def _important_usage_capacity(path: Path) -> Tuple[Optional[int], Dict[str, Any]]:
    """Optionally measure macOS capacity available for important app usage.

    PyObjC is not a package dependency, so its absence is a truthful optional
    state rather than a preflight failure.  Non-macOS hosts use the conservative
    immediately-free fallback.
    """

    provider = "Foundation.NSURLVolumeAvailableCapacityForImportantUsageKey"
    if sys.platform != "darwin":
        return None, {
            "status": "unsupported_platform",
            "provider": None,
        }
    try:
        from Foundation import (  # type: ignore[import-not-found]
            NSURL,
            NSURLVolumeAvailableCapacityForImportantUsageKey,
        )
    except Exception:  # The optional bridge is outside the packaged runtime contract.
        return None, {
            "status": "provider_unavailable",
            "provider": provider,
        }
    try:
        url = NSURL.fileURLWithPath_(str(path))
        values, error = url.resourceValuesForKeys_error_(
            [NSURLVolumeAvailableCapacityForImportantUsageKey], None
        )
        raw = (
            values.get(NSURLVolumeAvailableCapacityForImportantUsageKey)
            if values is not None and error is None
            else None
        )
        value = int(raw) if raw is not None else 0
    except Exception:  # Optional system bridge failures must degrade truthfully.
        return None, {
            "status": "measurement_unavailable",
            "provider": provider,
        }
    if value <= 0:
        return None, {
            "status": "measurement_unavailable",
            "provider": provider,
        }
    return value, {
        "status": "measured",
        "provider": provider,
    }


def _persist_capacity_receipt(root: Path, receipt: Mapping[str, Any]) -> Path:
    receipts = _private_directory(
        _private_directory(root / "wikidict-current-refresh") / "capacity-receipts"
    )
    digest = receipt.get("receipt_digest")
    if not isinstance(digest, str) or HEX64_RE.fullmatch(digest) is None:
        raise CurrentRefreshError("capacity_receipt_invalid", "capacity receipt digest is invalid")
    path = receipts / ("capacity-" + digest + ".json")
    try:
        _write_json_exclusive(path, receipt)
    except FileExistsError:
        if _read_json(path, recover_publication_alias=True) != dict(receipt):
            raise CurrentRefreshError(
                "capacity_receipt_conflict", "immutable capacity receipt conflicts"
            )
    return path


def capacity_preflight(
    state_root: Union[str, Path],
    decision_path: Optional[Union[str, Path]] = None,
) -> Dict[str, Any]:
    """Measure the current target volume/host against the locked budgets.

    Frozen measurements in the ADR are provenance only.  This function always
    calls the current filesystem and host APIs and performs an owner-only write
    probe in the selected state directory.
    """

    decision = load_refresh_decision(decision_path)
    root = _canonical_state_root(state_root, create=True)
    usage = shutil.disk_usage(str(root))
    important_usage, important_usage_measurement = _important_usage_capacity(root)
    if important_usage is not None and important_usage < usage.free:
        important_usage = None
        important_usage_measurement = {
            **important_usage_measurement,
            "status": "measurement_inconsistent_below_immediate_free",
        }
    memory = _physical_memory_bytes()
    cpus = os.cpu_count()
    rss = _current_rss_bytes()
    probe = root / (".refresh-preflight-%s" % uuid.uuid4().hex)
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
    if hasattr(os, "O_NOFOLLOW"):
        flags |= os.O_NOFOLLOW
    writable = False
    descriptor = -1
    try:
        descriptor = os.open(str(probe), flags, 0o600)
        os.write(descriptor, b"hapa-current-refresh-preflight\n")
        os.fsync(descriptor)
        writable = True
    except OSError:
        writable = False
    finally:
        if descriptor >= 0:
            os.close(descriptor)
        try:
            probe.unlink()
        except FileNotFoundError:
            pass
    budgets = dict(decision["capacity_preflight"]["budgets"])
    peak_allocation = (
        budgets["selected_compressed_artifacts_max_bytes"]
        + budgets["staging_temp_max_bytes"]
        + budgets["final_index_max_bytes"]
        + budgets["backup_bundle_and_working_headroom_max_bytes"]
    )
    required_start = peak_allocation + budgets["operating_reserve_bytes"]
    available_for_start = max(
        usage.free,
        important_usage if important_usage is not None else 0,
    )
    capacity_basis = (
        "macos_important_usage_with_immediate_reserve"
        if important_usage is not None
        else "immediately_free_conservative_fallback"
    )
    checks = {
        "state_root_owner_write_probe": writable,
        "selected_manifest_within_compressed_ceiling": MANIFEST_COMPRESSED_BYTES
        <= budgets["selected_compressed_artifacts_max_bytes"],
        "current_free_space_at_or_above_start_gate": available_for_start
        >= budgets["minimum_free_before_start_bytes"],
        "immediately_free_space_preserves_untouched_reserve": usage.free
        >= budgets["operating_reserve_bytes"],
        "budget_arithmetic_matches_start_gate": required_start
        == budgets["minimum_free_before_start_bytes"],
        "physical_memory_measured": memory is not None,
        "physical_memory_supports_process_ceiling": memory is not None
        and memory >= budgets["process_rss_max_bytes"],
        "logical_cpu_count_measured": isinstance(cpus, int) and cpus > 0,
        "current_rss_below_process_ceiling": rss is not None
        and rss < budgets["process_rss_max_bytes"],
        "io_chunk_bounded_by_process_ceiling": budgets["io_chunk_max_bytes"]
        <= budgets["process_rss_max_bytes"],
    }
    ok = all(checks.values())
    measured_at, expires_at = _capacity_window()
    report: Dict[str, Any] = {
        "schema": CAPACITY_SCHEMA,
        "decision_id": DECISION_ID,
        "snapshot_date": SNAPSHOT_DATE,
        "measured_at": measured_at,
        "expires_at": expires_at,
        "receipt_ttl_seconds": CAPACITY_RECEIPT_TTL_SECONDS,
        "append_only_observation": True,
        "measured_path": str(root),
        "filesystem_device": int(os.stat(str(root)).st_dev),
        "measurements_are_current_not_frozen_adr_facts": True,
        "volume_total_bytes": usage.total,
        "immediately_free_bytes": usage.free,
        "important_usage_available_bytes": important_usage,
        "important_usage_measurement": important_usage_measurement,
        "estimated_reclaimable_bytes": (
            max(0, important_usage - usage.free)
            if important_usage is not None
            else None
        ),
        "build_peak_bytes": peak_allocation,
        "untouched_reserve_bytes": budgets["operating_reserve_bytes"],
        "available_for_start_gate_bytes": available_for_start,
        "capacity_basis": capacity_basis,
        # Backward-compatible aliases retained for v1 readers.
        "free_bytes": usage.free,
        "physical_memory_bytes": memory,
        "logical_cpu_count": cpus,
        "current_process_max_rss_bytes": rss,
        "budgets": budgets,
        "peak_allocation_components": {
            "selected_compressed_artifacts_max_bytes": budgets[
                "selected_compressed_artifacts_max_bytes"
            ],
            "staging_temp_max_bytes": budgets["staging_temp_max_bytes"],
            "final_index_max_bytes": budgets["final_index_max_bytes"],
            "backup_bundle_and_working_headroom_max_bytes": budgets[
                "backup_bundle_and_working_headroom_max_bytes"
            ],
            "operating_reserve_bytes": budgets["operating_reserve_bytes"],
        },
        "derived_peak_allocation_bytes": peak_allocation,
        "derived_start_gate_bytes": required_start,
        "checks": checks,
        "ok": ok,
        "result": "capacity_ready_for_attempt_only" if ok else "capacity_blocked",
        "capacity_blocked": not ok,
        "truth_state": "partial",
        "claim_limit": "capacity_permission_only_not_fetch_import_backup_or_activation_proof",
    }
    report["receipt_digest"] = _capacity_receipt_digest(report)
    receipt_path = _persist_capacity_receipt(root, report)
    return {
        **report,
        "receipt_path": str(receipt_path),
        "receipt_freshness": (
            "live" if capacity_receipt_is_live(report) else "expired"
        ),
    }


@dataclass(frozen=True)
class AcquisitionSpec:
    """One exact source object acquired by the resumable vault."""

    key: str
    language: str
    table: str
    snapshot_date: str
    filename: str
    source_url: str
    expected_bytes: int
    expected_sha1: Optional[str]
    expected_sha256: Optional[str]
    synthetic: bool = False

    def as_dict(self) -> Dict[str, Any]:
        return {
            "key": self.key,
            "language": self.language,
            "table": self.table,
            "snapshot_date": self.snapshot_date,
            "filename": self.filename,
            "source_url": self.source_url,
            "expected_bytes": self.expected_bytes,
            "expected_sha1": self.expected_sha1,
            "expected_sha256": self.expected_sha256,
            "synthetic": self.synthetic,
        }

    def validate(self) -> None:
        if SAFE_KEY_RE.fullmatch(self.key) is None:
            raise CurrentRefreshError("acquisition_spec_invalid", "artifact key is unsafe")
        if self.language not in LANGUAGES:
            raise CurrentRefreshError("acquisition_spec_invalid", "artifact language is outside the closure")
        if self.table not in set(TABLES) | {"dumpstatus"}:
            raise CurrentRefreshError("acquisition_spec_invalid", "artifact table is unsupported")
        if not re.fullmatch(r"[0-9]{8}", self.snapshot_date):
            raise CurrentRefreshError("acquisition_spec_invalid", "snapshot date must be an eight-digit pin")
        if "/" in self.filename or self.filename in {"", ".", ".."}:
            raise CurrentRefreshError("acquisition_spec_invalid", "artifact filename is unsafe")
        if isinstance(self.expected_bytes, bool) or not isinstance(self.expected_bytes, int) or self.expected_bytes <= 0:
            raise CurrentRefreshError("acquisition_spec_invalid", "artifact expected byte length is invalid")
        if self.expected_bytes > EXPECTED_BUDGETS["selected_compressed_artifacts_max_bytes"]:
            raise CurrentRefreshError(
                "acquisition_spec_invalid", "artifact exceeds the locked compressed-object ceiling"
            )
        if self.expected_sha1 is not None and HEX40_RE.fullmatch(self.expected_sha1) is None:
            raise CurrentRefreshError("acquisition_spec_invalid", "artifact expected SHA-1 is invalid")
        if self.expected_sha256 is not None and HEX64_RE.fullmatch(self.expected_sha256) is None:
            raise CurrentRefreshError("acquisition_spec_invalid", "artifact expected SHA-256 is invalid")
        if self.expected_sha1 is None and self.expected_sha256 is None:
            raise CurrentRefreshError("acquisition_spec_invalid", "artifact requires a pinned checksum")
        if self.synthetic:
            if not self.source_url.startswith("fixture://"):
                raise CurrentRefreshError("acquisition_spec_invalid", "synthetic artifacts require fixture URLs")
        else:
            wiki = WIKIS[self.language]
            if self.snapshot_date != SNAPSHOT_DATE:
                raise CurrentRefreshError("acquisition_spec_invalid", "production date drifted")
            expected = "https://dumps.wikimedia.org/%s/%s/%s" % (
                wiki,
                SNAPSHOT_DATE,
                "dumpstatus.json" if self.table == "dumpstatus" else self.filename,
            )
            if self.source_url != expected or "/latest/" in self.source_url:
                raise CurrentRefreshError("acquisition_spec_invalid", "production URL is not the exact dated lock")


class StrictHTTPSResponse:
    """Small response adapter used by :class:`StrictHTTPSTransport`."""

    def __init__(self, response: Any) -> None:
        self._response = response
        self.url = response.geturl()
        self.status = int(getattr(response, "status", response.getcode()))
        self.headers = response.headers

    def read(self, size: int) -> bytes:
        return self._response.read(size)

    def close(self) -> None:
        self._response.close()

    def __enter__(self) -> "StrictHTTPSResponse":
        return self

    def __exit__(self, *_args: Any) -> None:
        self.close()


class _RejectRedirects(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req: Any, fp: Any, code: int, msg: str, headers: Any, newurl: str) -> None:
        raise CurrentRefreshError("redirect_refused", "HTTP redirects are forbidden for dated dump acquisition")


class StrictHTTPSTransport:
    """HTTPS transport that refuses redirects and supports exact byte resume."""

    def __init__(self, timeout_seconds: int = 60) -> None:
        if isinstance(timeout_seconds, bool) or not isinstance(timeout_seconds, int) or timeout_seconds <= 0:
            raise CurrentRefreshError("transport_invalid", "timeout must be a positive integer")
        self.timeout_seconds = timeout_seconds
        self._opener = urllib.request.build_opener(_RejectRedirects())

    def open(self, url: str, offset: int) -> StrictHTTPSResponse:
        request = urllib.request.Request(
            url,
            method="GET",
            headers={
                "Accept-Encoding": "identity",
                "User-Agent": WIKIMEDIA_USER_AGENT,
            },
        )
        if offset:
            request.add_header("Range", "bytes=%d-" % offset)
        try:
            response = self._opener.open(request, timeout=self.timeout_seconds)
        except CurrentRefreshError:
            raise
        except (urllib.error.URLError, socket.timeout, OSError) as exc:
            raise CurrentRefreshError("fetch_failed", "exact dated HTTPS fetch failed") from exc
        return StrictHTTPSResponse(response)


def _open_regular(path: Path, flags: int, mode: int = 0o600) -> int:
    if hasattr(os, "O_NOFOLLOW"):
        flags |= os.O_NOFOLLOW
    try:
        descriptor = os.open(str(path), flags, mode)
    except FileExistsError:
        raise
    except OSError as exc:
        raise CurrentRefreshError("unsafe_managed_file", "managed file is unsafe or unavailable") from exc
    details = os.fstat(descriptor)
    if not stat.S_ISREG(details.st_mode) or details.st_nlink != 1:
        os.close(descriptor)
        raise CurrentRefreshError("unsafe_managed_file", "managed file must be a single-link regular file")
    return descriptor


def _write_all(descriptor: int, value: bytes) -> None:
    view = memoryview(value)
    while view:
        written = os.write(descriptor, view)
        if written <= 0:
            raise CurrentRefreshError("write_failed", "managed write made no progress")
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
            raise CurrentRefreshError(
                "unsafe_managed_path", "receipt parent is not a real directory"
            )
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def _hash_descriptor(
    descriptor: int,
    chunk_bytes: int,
    *,
    progress: Optional[Callable[[bool], None]] = None,
) -> Tuple[int, str, str]:
    os.lseek(descriptor, 0, os.SEEK_SET)
    sha1 = hashlib.sha1()
    sha256 = hashlib.sha256()
    total = 0
    if progress is not None:
        progress(False)
    while True:
        chunk = os.read(descriptor, chunk_bytes)
        if not chunk:
            break
        total += len(chunk)
        sha1.update(chunk)
        sha256.update(chunk)
        if progress is not None:
            progress(False)
    return total, sha1.hexdigest(), sha256.hexdigest()


def _write_json_exclusive(
    path: Path, value: Mapping[str, Any]
) -> Tuple[int, int]:
    payload = (canonical_json(value) + "\n").encode("utf-8")
    if len(payload) > MAX_RECEIPT_BYTES:
        raise CurrentRefreshError("receipt_oversize", "receipt exceeds its byte ceiling")
    temporary = path.parent / (".receipt-stage-" + uuid.uuid4().hex)
    descriptor = -1
    identity: Optional[Tuple[int, int]] = None
    published = False
    try:
        descriptor = _open_regular(
            temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL
        )
        opened = os.fstat(descriptor)
        identity = (int(opened.st_dev), int(opened.st_ino))
        _write_all(descriptor, payload)
        _fsync_receipt_file(descriptor)
        os.close(descriptor)
        descriptor = -1
        os.link(str(temporary), str(path), follow_symlinks=False)
        published = True
        final = path.lstat()
        if identity != (int(final.st_dev), int(final.st_ino)):
            raise CurrentRefreshError(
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
                    raise CurrentRefreshError(
                        "receipt_publication_cleanup_refused",
                        "receipt cleanup identity differs from this attempt",
                    )
                candidate.unlink()
                if candidate.exists() or candidate.is_symlink():
                    raise CurrentRefreshError(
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


def _write_json_replace(path: Path, value: Mapping[str, Any]) -> None:
    temporary = path.parent / (".incoming-%s" % uuid.uuid4().hex)
    _write_json_exclusive(temporary, value)
    os.replace(str(temporary), str(path))


class ResumableArtifactVault:
    """Owner-only staged acquisition with content-addressed publication."""

    def __init__(
        self,
        state_root: Union[str, Path],
        *,
        chunk_bytes: int = DEFAULT_CHUNK_BYTES,
        capacity_control_root: Optional[Union[str, Path]] = None,
    ) -> None:
        if (
            isinstance(chunk_bytes, bool)
            or not isinstance(chunk_bytes, int)
            or chunk_bytes <= 0
            or chunk_bytes > EXPECTED_BUDGETS["io_chunk_max_bytes"]
        ):
            raise CurrentRefreshError("chunk_limit_invalid", "I/O chunk must be within the locked 8 MiB ceiling")
        self.chunk_bytes = chunk_bytes
        self.state_root = _canonical_state_root(state_root, create=True)
        self.capacity_control_root = canonical_capacity_control_root(
            capacity_control_root
        )
        if _inside(self.capacity_control_root, self.state_root) or _inside(
            self.state_root, self.capacity_control_root
        ):
            raise CurrentRefreshError(
                "capacity_control_replaceable",
                "capacity control and replaceable application state must be disjoint",
            )
        self.root = _private_directory(self.state_root / "wikidict-current-refresh")
        self.partials = _private_directory(self.root / "partials")
        self.objects = _private_directory(self.root / "objects" / "sha256")
        self.receipts = _private_directory(self.root / "receipts")
        self.quarantine = _private_directory(self.root / "quarantine")
        self.locks = _private_directory(self.root / "locks")

    @staticmethod
    def _spec_id(spec: AcquisitionSpec) -> str:
        return _sha256_json(spec.as_dict())

    def partial_path(self, spec: AcquisitionSpec) -> Path:
        return self.partials / (self._spec_id(spec) + ".partial")

    def receipt_path(self, spec: AcquisitionSpec) -> Path:
        return self.receipts / (self._spec_id(spec) + ".json")

    def object_path(self, digest: str) -> Path:
        if HEX64_RE.fullmatch(digest) is None:
            raise CurrentRefreshError("digest_invalid", "object digest is invalid")
        return self.objects / digest[:2] / digest

    def _verify_object(
        self,
        digest: str,
        expected_bytes: int,
        *,
        progress: Optional[Callable[[bool], None]] = None,
    ) -> Path:
        path, _observed_sha1 = self._verify_object_facts(
            digest, expected_bytes, progress=progress
        )
        return path

    def _verify_object_facts(
        self,
        digest: str,
        expected_bytes: int,
        *,
        progress: Optional[Callable[[bool], None]] = None,
    ) -> Tuple[Path, str]:
        path = self.object_path(digest)
        descriptor = _open_regular(path, os.O_RDONLY)
        try:
            total, observed_sha1, observed = _hash_descriptor(
                descriptor, self.chunk_bytes, progress=progress
            )
        finally:
            os.close(descriptor)
        if total != expected_bytes or observed != digest:
            raise CurrentRefreshError("object_integrity_failed", "content-addressed object does not verify")
        return path, observed_sha1

    def verified_receipt(
        self,
        spec: AcquisitionSpec,
        *,
        progress: Optional[Callable[[bool], None]] = None,
    ) -> Optional[Dict[str, Any]]:
        spec.validate()
        path = self.receipt_path(spec)
        if not path.exists():
            return None
        value = _read_json(path, recover_publication_alias=True)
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
            or value.get("claim_limit")
            != "verified_source_bytes_not_import_backup_restore_activation_or_lexical_truth"
            or value.get("receipt_digest") != _receipt_digest(value)
        ):
            raise CurrentRefreshError("receipt_integrity_failed", "artifact receipt does not verify")
        digest = value.get("local_sha256")
        if not isinstance(digest, str):
            raise CurrentRefreshError("receipt_integrity_failed", "artifact receipt lacks local SHA-256")
        expected_license = {
            "source_terms_url": "https://foundation.wikimedia.org/wiki/Policy:Terms_of_Use"
            if not spec.synthetic
            else None,
            "current_snapshot_relabelled_cc0": False,
            "redistribution_requires_separate_rights_gate": not spec.synthetic,
            "synthetic_fixture": spec.synthetic,
        }
        expected_relpath = "objects/sha256/%s/%s" % (digest[:2], digest)
        if (
            value.get("license_provenance") != expected_license
            or value.get("object_relpath") != expected_relpath
            or (spec.expected_sha256 is not None and digest != spec.expected_sha256)
        ):
            raise CurrentRefreshError("receipt_integrity_failed", "artifact receipt custody binding drifted")
        _object, observed_sha1 = self._verify_object_facts(
            digest, spec.expected_bytes, progress=progress
        )
        if value.get("observed_sha1") != observed_sha1:
            raise CurrentRefreshError("receipt_integrity_failed", "artifact receipt SHA-1 differs from local bytes")
        if spec.expected_sha1 is not None and observed_sha1 != spec.expected_sha1:
            raise CurrentRefreshError("receipt_integrity_failed", "artifact differs from its official SHA-1")
        return value

    def _quarantine_partial(
        self,
        spec: AcquisitionSpec,
        reason: str,
        *,
        progress: Optional[Callable[[bool], None]] = None,
    ) -> None:
        partial = self.partial_path(spec)
        if not partial.exists():
            return
        suffix = uuid.uuid4().hex
        target = self.quarantine / (self._spec_id(spec) + "-" + suffix + ".partial")
        record_path = target.with_suffix(".json")
        record = {
            "schema": "hapa.language.wikidict-current-quarantine.v1",
            "spec": spec.as_dict(),
            "reason": reason,
            "truth_state": "quarantined",
            "queryable": False,
        }
        record["receipt_digest"] = _receipt_digest(record)
        partial_identity = _path_identity(partial, kind="file")
        record_identity: Optional[Tuple[int, int]] = None
        try:
            if progress is not None:
                progress(True)
            os.replace(str(partial), str(target))
            _require_path_identity(
                target,
                partial_identity,
                kind="file",
                code="quarantine_target_identity_drift",
            )
            if progress is not None:
                progress(True)
            record_identity = _write_json_exclusive(record_path, record)
            if progress is not None:
                progress(True)
        except BaseException as original:
            cleanup_errors: List[BaseException] = []
            if record_identity is not None and (
                record_path.exists() or record_path.is_symlink()
            ):
                try:
                    _require_path_identity(
                        record_path,
                        record_identity,
                        kind="file",
                        code="quarantine_record_rollback_identity_drift",
                    )
                    record_path.unlink()
                except BaseException as cleanup:
                    cleanup_errors.append(cleanup)
            if target.exists() or target.is_symlink():
                try:
                    if partial.exists() or partial.is_symlink():
                        raise CurrentRefreshError(
                            "quarantine_rollback_conflict",
                            "partial rollback path is occupied",
                        )
                    _require_path_identity(
                        target,
                        partial_identity,
                        kind="file",
                        code="quarantine_target_rollback_identity_drift",
                    )
                    os.replace(str(target), str(partial))
                except BaseException as cleanup:
                    cleanup_errors.append(cleanup)
            if cleanup_errors:
                _raise_cleanup_failure(
                    "quarantine_rollback_failed",
                    "quarantine publication could not be rolled back exactly",
                    original,
                    cleanup_errors[0],
                )
            raise

    @contextmanager
    def _spec_lock(self, spec: AcquisitionSpec) -> Iterator[None]:
        path = self.locks / (self._spec_id(spec) + ".lock")
        descriptor = _open_regular(path, os.O_RDWR | os.O_CREAT, 0o600)
        try:
            fcntl.flock(descriptor, fcntl.LOCK_EX)
            yield
        finally:
            try:
                fcntl.flock(descriptor, fcntl.LOCK_UN)
            finally:
                os.close(descriptor)

    @staticmethod
    def _header(response: Any, name: str) -> Optional[str]:
        headers = getattr(response, "headers", {})
        if hasattr(headers, "get"):
            value = headers.get(name)
            return str(value) if value is not None else None
        return None

    @staticmethod
    def _response_read(response: Any, size: int) -> Any:
        try:
            return response.read(size)
        except Exception as exc:
            raise CurrentRefreshError(
                "fetch_interrupted", "transport read was interrupted before verification"
            ) from exc

    def acquire(
        self,
        spec: AcquisitionSpec,
        transport: Any,
        *,
        byte_budget: Optional[int] = None,
        progress: Optional[Callable[[bool], None]] = None,
        capacity_close: Optional[Callable[[], Mapping[str, Any]]] = None,
    ) -> Dict[str, Any]:
        """Acquire or resume one exact object.

        ``byte_budget`` provides a clean interruption point for schedulers and
        fixture tests.  A budget-limited result remains non-queryable partial
        state and can be resumed by a later call.
        """

        spec.validate()
        with self._spec_lock(spec):
            return self._acquire_locked(
                spec,
                transport,
                byte_budget=byte_budget,
                progress=progress,
                capacity_close=capacity_close,
            )

    def _acquire_locked(
        self,
        spec: AcquisitionSpec,
        transport: Any,
        *,
        byte_budget: Optional[int],
        progress: Optional[Callable[[bool], None]],
        capacity_close: Optional[Callable[[], Mapping[str, Any]]],
    ) -> Dict[str, Any]:
        existing = self.verified_receipt(spec, progress=progress)
        if existing is not None:
            return existing
        if byte_budget is not None and (
            isinstance(byte_budget, bool) or not isinstance(byte_budget, int) or byte_budget <= 0
        ):
            raise CurrentRefreshError("byte_budget_invalid", "byte budget must be a positive integer")
        fetch_started = time.monotonic()
        partial = self.partial_path(spec)
        descriptor = _open_regular(partial, os.O_RDWR | os.O_CREAT, 0o600)
        try:
            observed, sha1_hex, sha256_hex = _hash_descriptor(
                descriptor, self.chunk_bytes, progress=progress
            )
            if observed > spec.expected_bytes:
                raise CurrentRefreshError("partial_oversize", "partial object exceeds expected bytes")
            sha1 = hashlib.sha1()
            sha256 = hashlib.sha256()
            os.lseek(descriptor, 0, os.SEEK_SET)
            while True:
                chunk = os.read(descriptor, self.chunk_bytes)
                if not chunk:
                    break
                sha1.update(chunk)
                sha256.update(chunk)
                if progress is not None:
                    progress(False)
            if sha1.hexdigest() != sha1_hex or sha256.hexdigest() != sha256_hex:
                raise CurrentRefreshError("partial_integrity_failed", "partial hash replay changed")
            if time.monotonic() - fetch_started > EXPECTED_BUDGETS["fetch_max_seconds"]:
                raise CurrentRefreshError(
                    "fetch_deadline_exceeded", "acquisition exceeded the locked fetch deadline"
                )
            os.lseek(descriptor, 0, os.SEEK_END)
            remaining_budget = byte_budget
            if observed < spec.expected_bytes:
                response = transport.open(spec.source_url, observed)
                try:
                    if getattr(response, "url", None) != spec.source_url:
                        raise CurrentRefreshError("redirect_or_url_drift", "transport final URL differs from the exact lock")
                    status = getattr(response, "status", None)
                    if observed == 0 and status != 200:
                        raise CurrentRefreshError("http_status_invalid", "fresh acquisition requires HTTP status 200")
                    if observed > 0:
                        expected_range = "bytes %d-%d/%d" % (observed, spec.expected_bytes - 1, spec.expected_bytes)
                        if status != 206 or self._header(response, "Content-Range") != expected_range:
                            raise CurrentRefreshError("resume_range_invalid", "resume requires the exact remaining byte range")
                    content_length = self._header(response, "Content-Length")
                    content_encoding = self._header(response, "Content-Encoding")
                    if content_encoding is not None and content_encoding.lower() not in {"", "identity"}:
                        raise CurrentRefreshError(
                            "content_encoding_invalid",
                            "transport content encoding would change the locked source bytes",
                        )
                    if content_length is not None:
                        try:
                            length_value = int(content_length)
                        except ValueError as exc:
                            raise CurrentRefreshError("content_length_invalid", "Content-Length is not numeric") from exc
                        if length_value != spec.expected_bytes - observed:
                            raise CurrentRefreshError("content_length_invalid", "Content-Length differs from exact remaining bytes")
                    while observed < spec.expected_bytes and (remaining_budget is None or remaining_budget > 0):
                        if progress is not None:
                            progress(False)
                        if time.monotonic() - fetch_started > EXPECTED_BUDGETS["fetch_max_seconds"]:
                            raise CurrentRefreshError(
                                "fetch_deadline_exceeded",
                                "acquisition exceeded the locked fetch deadline",
                            )
                        request = min(self.chunk_bytes, spec.expected_bytes - observed)
                        if remaining_budget is not None:
                            request = min(request, remaining_budget)
                        value = self._response_read(response, request)
                        # A heartbeat can fail while the socket read blocks.
                        # Re-check after bytes return and before allocating
                        # them to managed custody.
                        if progress is not None:
                            progress(True)
                        if value is None or not isinstance(value, (bytes, bytearray, memoryview)):
                            raise CurrentRefreshError("stream_invalid", "transport did not return bytes")
                        chunk = bytes(value)
                        if not chunk:
                            raise CurrentRefreshError("stream_truncated", "transport ended before expected bytes")
                        if len(chunk) > request:
                            raise CurrentRefreshError("stream_overread", "transport exceeded the bounded read request")
                        _write_all(descriptor, chunk)
                        sha1.update(chunk)
                        sha256.update(chunk)
                        observed += len(chunk)
                        if progress is not None:
                            progress(False)
                        if remaining_budget is not None:
                            remaining_budget -= len(chunk)
                    if observed == spec.expected_bytes:
                        extra = self._response_read(response, 1)
                        if extra not in {b"", None}:
                            raise CurrentRefreshError("stream_oversize", "transport supplied bytes beyond the exact lock")
                finally:
                    if hasattr(response, "close"):
                        response.close()
            if progress is not None:
                progress(True)
            os.fsync(descriptor)
            sha1_hex = sha1.hexdigest()
            sha256_hex = sha256.hexdigest()
        except Exception as exc:
            if descriptor >= 0:
                try:
                    os.fsync(descriptor)
                except OSError:
                    pass
            os.close(descriptor)
            descriptor = -1
            reason = exc.code if isinstance(exc, CurrentRefreshError) else "acquisition_failed"
            resumable = reason.startswith("capacity_") or reason in {"fetch_failed", "fetch_interrupted", "fetch_deadline_exceeded", "stream_truncated", "acquisition_interrupted"} or isinstance(
                exc, (OSError, socket.timeout)
            )
            if not resumable:
                self._quarantine_partial(spec, reason, progress=progress)
            raise
        finally:
            if descriptor >= 0:
                os.close(descriptor)
        if observed < spec.expected_bytes:
            partial_record = {
                "schema": PARTIAL_RECEIPT_SCHEMA,
                "spec": spec.as_dict(),
                "observed_bytes": observed,
                "observed_sha1": sha1_hex,
                "observed_sha256": sha256_hex,
                "verified": False,
                "queryable": False,
                "truth_state": "partial",
            }
            partial_record["receipt_digest"] = _receipt_digest(partial_record)
            _write_json_replace(partial.with_suffix(".partial.json"), partial_record)
            return partial_record
        if spec.expected_sha1 is not None and sha1_hex != spec.expected_sha1:
            self._quarantine_partial(
                spec, "official_sha1_mismatch", progress=progress
            )
            raise CurrentRefreshError("official_sha1_mismatch", "artifact differs from official SHA-1")
        if spec.expected_sha256 is not None and sha256_hex != spec.expected_sha256:
            self._quarantine_partial(
                spec, "pinned_sha256_mismatch", progress=progress
            )
            raise CurrentRefreshError("pinned_sha256_mismatch", "artifact differs from pinned SHA-256")
        if progress is not None:
            progress(True)
        object_dir = _private_directory(self.objects / sha256_hex[:2])
        target = object_dir / sha256_hex
        object_published = False
        receipt_published = False
        object_identity: Optional[Tuple[int, int]] = None
        receipt_identity: Optional[Tuple[int, int]] = None
        if target.exists():
            self._verify_object(
                sha256_hex, spec.expected_bytes, progress=progress
            )
        else:
            if progress is not None:
                progress(True)
            object_identity = _path_identity(partial, kind="file")
            os.replace(str(partial), str(target))
            object_published = True
            _require_path_identity(
                target,
                object_identity,
                kind="file",
                code="object_publication_identity_drift",
            )
            os.chmod(str(target), 0o600)
            if progress is not None:
                progress(True)
        receipt = {
            "schema": ACQUISITION_RECEIPT_SCHEMA,
            "spec": spec.as_dict(),
            "expected_bytes": spec.expected_bytes,
            "observed_bytes": observed,
            "official_sha1": spec.expected_sha1,
            "observed_sha1": sha1_hex,
            "pinned_source_sha256": spec.expected_sha256,
            "local_sha256": sha256_hex,
            "object_relpath": "objects/sha256/%s/%s" % (sha256_hex[:2], sha256_hex),
            "verified": True,
            "queryable": True,
            "truth_state": "current_staged",
            "license_provenance": {
                "source_terms_url": "https://foundation.wikimedia.org/wiki/Policy:Terms_of_Use"
                if not spec.synthetic
                else None,
                "current_snapshot_relabelled_cc0": False,
                "redistribution_requires_separate_rights_gate": not spec.synthetic,
                "synthetic_fixture": spec.synthetic,
            },
            "claim_limit": "verified_source_bytes_not_import_backup_restore_activation_or_lexical_truth",
        }
        receipt["receipt_digest"] = _receipt_digest(receipt)
        receipt_path = self.receipt_path(spec)
        try:
            if progress is not None:
                progress(True)
            try:
                receipt_identity = _write_json_exclusive(receipt_path, receipt)
                receipt_published = True
            except FileExistsError:
                existing = self.verified_receipt(spec)
                if existing != receipt:
                    raise CurrentRefreshError(
                        "receipt_conflict", "immutable artifact receipt conflicts"
                    )
            if progress is not None:
                progress(True)
            # The object/receipt names are reversible until the device lease
            # closes successfully.  A close failure removes the receipt and
            # returns a newly published object to its exact partial path.
            if capacity_close is not None:
                capacity_close()
        except BaseException as original:
            cleanup_errors: List[BaseException] = []
            if receipt_published:
                try:
                    assert receipt_identity is not None
                    _require_path_identity(
                        receipt_path,
                        receipt_identity,
                        kind="file",
                        code="receipt_rollback_identity_drift",
                    )
                    receipt_path.unlink()
                    if receipt_path.exists() or receipt_path.is_symlink():
                        raise CurrentRefreshError(
                            "receipt_rollback_incomplete",
                            "current artifact receipt remains after rollback",
                        )
                except BaseException as cleanup:
                    cleanup_errors.append(cleanup)
            if object_published:
                try:
                    assert object_identity is not None
                    if not target.exists() and not target.is_symlink():
                        raise CurrentRefreshError(
                            "publication_rollback_missing",
                            "published current artifact is unavailable",
                        )
                    if partial.exists() or partial.is_symlink():
                        raise CurrentRefreshError(
                            "publication_rollback_conflict",
                            "current artifact partial rollback path is occupied",
                        )
                    _require_path_identity(
                        target,
                        object_identity,
                        kind="file",
                        code="object_rollback_identity_drift",
                    )
                    os.replace(str(target), str(partial))
                except BaseException as cleanup:
                    cleanup_errors.append(cleanup)
            if cleanup_errors:
                _raise_cleanup_failure(
                    "publication_rollback_failed",
                    "current artifact receipt/object rollback failed",
                    original,
                    cleanup_errors[0],
                )
            raise
        _strict_unlink_staging(partial)
        _strict_unlink_staging(partial.with_suffix(".partial.json"))
        return receipt


def _artifact_spec(row: Mapping[str, Any]) -> AcquisitionSpec:
    return AcquisitionSpec(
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


def _dumpstatus_spec(row: Mapping[str, Any]) -> AcquisitionSpec:
    return AcquisitionSpec(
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


class CurrentDumpAcquirer:
    """ADR-locked production acquisition facade.

    Network use is never implicit: callers must pass ``allow_network=True`` or
    provide an explicit transport.  Construction and status inspection do not
    download anything.
    """

    def __init__(
        self,
        state_root: Union[str, Path],
        *,
        decision_path: Optional[Union[str, Path]] = None,
        chunk_bytes: int = DEFAULT_CHUNK_BYTES,
        capacity_control_root: Optional[Union[str, Path]] = None,
    ) -> None:
        self.decision_path = decision_path
        self.decision = load_refresh_decision(decision_path)
        self.vault = ResumableArtifactVault(
            state_root,
            chunk_bytes=chunk_bytes,
            capacity_control_root=capacity_control_root,
        )
        self.artifact_specs = {
            (row["language"], row["table"]): _artifact_spec(row)
            for row in _validated_artifact_rows(self.decision)
        }
        self.dumpstatus_specs = {
            row["language"]: _dumpstatus_spec(row)
            for row in _validated_dumpstatus_rows(self.decision)
        }

    def status(self) -> Dict[str, Any]:
        rows = []
        verified_count = 0
        verified_artifact_count = 0
        verified_dumpstatus_count = 0
        partial_count = 0
        for spec in list(self.dumpstatus_specs.values()) + list(self.artifact_specs.values()):
            receipt = self.vault.verified_receipt(spec)
            verified = receipt is not None
            if verified and spec.table == "dumpstatus":
                assert receipt is not None
                self._validate_dumpstatus(spec.language, receipt)
            verified_count += int(verified)
            if verified and spec.table == "dumpstatus":
                verified_dumpstatus_count += 1
            if verified and spec.table in TABLES:
                verified_artifact_count += 1
            partial_bytes = 0
            acquisition_state = "verified" if verified else "missing"
            if not verified:
                partial_path = self.vault.partial_path(spec)
                try:
                    details = partial_path.lstat()
                except FileNotFoundError:
                    details = None
                if details is not None:
                    if not stat.S_ISREG(details.st_mode) or details.st_nlink != 1:
                        raise CurrentRefreshError(
                            "unsafe_managed_file", "partial status path is unsafe"
                        )
                    partial_bytes = int(details.st_size)
                    acquisition_state = "partial"
                    partial_count += 1
            rows.append(
                {
                    "language": spec.language,
                    "table": spec.table,
                    "source_url": spec.source_url,
                    "expected_bytes": spec.expected_bytes,
                    "verified": verified,
                    "acquisition_state": acquisition_state,
                    "partial_bytes": partial_bytes,
                    "local_sha256": receipt.get("local_sha256") if receipt else None,
                }
            )
        return {
            "schema": "hapa.language.wikidict-current-acquisition-status.v1",
            "scope": "acquisition_closure_only",
            "decision_id": DECISION_ID,
            "snapshot_date": SNAPSHOT_DATE,
            "expected_records": 24,
            "verified_records": verified_count,
            "partial_records": partial_count,
            "missing_records": 24 - verified_count - partial_count,
            "unverified_records": 24 - verified_count,
            "verified_dumpstatus_records": verified_dumpstatus_count,
            "verified_artifact_records": verified_artifact_count,
            "production_artifacts_downloaded": verified_artifact_count > 0,
            "complete": verified_count == 24,
            "current_snapshot_complete": False,
            "production_current_coverage_claimed": False,
            "capacity_evaluated_by_status": False,
            "truth_state": "current_staged" if verified_count == 24 else "partial",
            "records": sorted(rows, key=lambda row: (row["language"], row["table"])),
        }

    @staticmethod
    def _transport(transport: Optional[Any], allow_network: bool) -> Any:
        if transport is not None:
            return transport
        if not allow_network:
            raise CurrentRefreshError("network_not_authorized", "production network acquisition requires explicit allow_network=True")
        return StrictHTTPSTransport()

    def _require_preflight(self) -> Dict[str, Any]:
        report = capacity_preflight(self.vault.state_root, self.decision_path)
        if not report["ok"]:
            raise CurrentRefreshError("capacity_preflight_failed", "current host does not pass every locked start gate")
        return report

    @staticmethod
    def _reservation_progress(
        reservation: CapacityReservation, *, force: bool = False
    ) -> None:
        try:
            reservation.check(force=force)
        except CapacityReservationError as exc:
            raise _translate_capacity_error(exc) from exc

    def acquire_dumpstatus(
        self,
        language: str,
        *,
        transport: Optional[Any] = None,
        allow_network: bool = False,
        byte_budget: Optional[int] = None,
    ) -> Dict[str, Any]:
        if language not in self.dumpstatus_specs:
            raise CurrentRefreshError("language_invalid", "language is outside the six-language closure")
        self._require_preflight()
        spec = self.dumpstatus_specs[language]
        try:
            reservation = CapacityReservationCoordinator(
                self.vault.capacity_control_root,
                create_registry=True,
            ).acquire(
                target_path=self.vault.root,
                operation_id="wikidict-dumpstatus-%s-%s" % (language, uuid.uuid4().hex),
                operation_type="wikidict_acquisition",
                build_peak_bytes=spec.expected_bytes + self.vault.chunk_bytes,
                untouched_reserve_bytes=EXPECTED_BUDGETS["operating_reserve_bytes"],
                idempotency_key="wikidict-acquire:" + uuid.uuid4().hex,
            )
            with reservation:
                progress = lambda force=False: self._reservation_progress(
                    reservation, force=force
                )
                receipt = self.vault.acquire(
                    spec,
                    self._transport(transport, allow_network),
                    byte_budget=byte_budget,
                    progress=progress,
                    capacity_close=reservation.close,
                )
        except CapacityReservationError as exc:
            raise _translate_capacity_error(exc) from exc
        if receipt.get("verified") is True:
            self._validate_dumpstatus(language, receipt)
        return receipt

    def acquire_artifact(
        self,
        language: str,
        table: str,
        *,
        transport: Optional[Any] = None,
        allow_network: bool = False,
        byte_budget: Optional[int] = None,
    ) -> Dict[str, Any]:
        key = (language, table)
        if key not in self.artifact_specs:
            raise CurrentRefreshError("artifact_not_selected", "artifact is outside the exact 18-record closure")
        self._require_preflight()
        dumpstatus = self.vault.verified_receipt(self.dumpstatus_specs[language])
        if dumpstatus is None:
            raise CurrentRefreshError("dumpstatus_not_verified", "exact dated dumpstatus must verify before an artifact")
        self._validate_dumpstatus(language, dumpstatus)
        spec = self.artifact_specs[key]
        try:
            reservation = CapacityReservationCoordinator(
                self.vault.capacity_control_root,
                create_registry=True,
            ).acquire(
                target_path=self.vault.root,
                operation_id="wikidict-artifact-%s-%s-%s"
                % (language, table, uuid.uuid4().hex),
                operation_type="wikidict_acquisition",
                build_peak_bytes=spec.expected_bytes + self.vault.chunk_bytes,
                untouched_reserve_bytes=EXPECTED_BUDGETS["operating_reserve_bytes"],
                idempotency_key="wikidict-acquire:" + uuid.uuid4().hex,
            )
            with reservation:
                progress = lambda force=False: self._reservation_progress(
                    reservation, force=force
                )
                receipt = self.vault.acquire(
                    spec,
                    self._transport(transport, allow_network),
                    byte_budget=byte_budget,
                    progress=progress,
                    capacity_close=reservation.close,
                )
                return receipt
        except CapacityReservationError as exc:
            raise _translate_capacity_error(exc) from exc

    def _validate_dumpstatus(self, language: str, receipt: Mapping[str, Any]) -> None:
        digest = receipt.get("local_sha256")
        if not isinstance(digest, str):
            raise CurrentRefreshError("dumpstatus_receipt_invalid", "dumpstatus receipt lacks a digest")
        spec = self.dumpstatus_specs[language]
        if digest != spec.expected_sha256:
            raise CurrentRefreshError(
                "dumpstatus_receipt_invalid", "dumpstatus local digest differs from its exact byte pin"
            )
        path = self.vault._verify_object(digest, spec.expected_bytes)
        raw = path.read_bytes()
        try:
            value = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise CurrentRefreshError("dumpstatus_invalid", "locked dumpstatus bytes are not UTF-8 JSON") from exc
        jobs = value.get("jobs") if isinstance(value, Mapping) else None
        if not isinstance(jobs, Mapping):
            raise CurrentRefreshError("dumpstatus_invalid", "dumpstatus jobs object is missing")
        for table in TABLES:
            spec = self.artifact_specs[(language, table)]
            job = jobs.get(JOBS[table])
            if not isinstance(job, Mapping) or job.get("status") != "done":
                raise CurrentRefreshError("dump_job_incomplete", "required dump job is not done")
            files = job.get("files")
            if not isinstance(files, Mapping) or spec.filename not in files:
                raise CurrentRefreshError("dumpstatus_invalid", "selected file is absent from its completed job")
            facts = files[spec.filename]
            if not isinstance(facts, Mapping):
                raise CurrentRefreshError("dumpstatus_invalid", "selected dump file facts are invalid")
            size = facts.get("size")
            sha1 = facts.get("sha1")
            if str(size) != str(spec.expected_bytes) or sha1 != spec.expected_sha1:
                raise CurrentRefreshError("dumpstatus_drift", "dumpstatus file size or SHA-1 differs from the lock")


class _SQLTupleParser:
    def __init__(self, table: str) -> None:
        self.table = table
        self.in_tuple = False
        self.in_quote = False
        self.escaped = False
        self.quote_closed = False
        self.field_started = False
        self.field_was_quoted = False
        self.field = bytearray()
        self.fields: List[Optional[bytes]] = []

    def _append(self, value: int) -> None:
        if len(self.field) >= MAX_SQL_FIELD_BYTES:
            raise CurrentRefreshError("sql_field_oversize", "SQL field exceeds its byte ceiling")
        self.field.append(value)

    def _finish_field(self) -> None:
        value = bytes(self.field) if self.field_was_quoted else bytes(self.field).strip()
        self.fields.append(None if not self.field_was_quoted and value == b"NULL" else value)
        if len(self.fields) > MAX_SQL_FIELDS:
            raise CurrentRefreshError("sql_tuple_oversize", "SQL tuple has too many fields")
        self.field = bytearray()
        self.field_started = False
        self.field_was_quoted = False
        self.quote_closed = False

    def feed(self, data: bytes) -> Tuple[int, List[Tuple[Optional[bytes], ...]], bool]:
        rows: List[Tuple[Optional[bytes], ...]] = []
        index = 0
        while index < len(data):
            value = data[index]
            index += 1
            if not self.in_tuple:
                if value in b" \t\r\n,":
                    continue
                if value == ord("("):
                    self.in_tuple = True
                    self.fields = []
                    continue
                if value == ord(";"):
                    return index, rows, True
                raise CurrentRefreshError("sql_syntax_invalid", "unexpected byte outside SQL tuple")
            if self.in_quote:
                if self.escaped:
                    escapes = {
                        ord("0"): 0,
                        ord("b"): 8,
                        ord("n"): 10,
                        ord("r"): 13,
                        ord("t"): 9,
                        ord("Z"): 26,
                    }
                    self._append(escapes.get(value, value))
                    self.escaped = False
                elif value == ord("\\"):
                    self.escaped = True
                elif value == ord("'"):
                    self.in_quote = False
                    self.quote_closed = True
                else:
                    self._append(value)
                continue
            if self.quote_closed:
                if value in b" \t\r\n":
                    continue
                if value == ord(","):
                    self._finish_field()
                    continue
                if value == ord(")"):
                    self._finish_field()
                    rows.append(tuple(self.fields))
                    self.in_tuple = False
                    continue
                raise CurrentRefreshError("sql_syntax_invalid", "unexpected byte after quoted field")
            if not self.field_started and value in b" \t\r\n":
                continue
            if not self.field_started and value == ord("'"):
                self.field_started = True
                self.field_was_quoted = True
                self.in_quote = True
                continue
            if value == ord(","):
                self._finish_field()
                continue
            if value == ord(")"):
                self._finish_field()
                rows.append(tuple(self.fields))
                self.in_tuple = False
                continue
            self.field_started = True
            self._append(value)
        return index, rows, False

    def require_finished(self) -> None:
        if self.in_tuple or self.in_quote or self.escaped or self.quote_closed:
            raise CurrentRefreshError("sql_truncated", "SQL stream ended inside a tuple")


def iter_sql_tuples(
    stream: BinaryIO,
    table: str,
    *,
    chunk_bytes: int = DEFAULT_CHUNK_BYTES,
) -> Iterator[Tuple[Optional[bytes], ...]]:
    """Yield tuples from matching MediaWiki INSERT statements in bounded chunks."""

    if table not in TABLES:
        raise CurrentRefreshError("sql_table_invalid", "SQL table is outside the selected route")
    if isinstance(chunk_bytes, bool) or not isinstance(chunk_bytes, int) or chunk_bytes <= 0 or chunk_bytes > EXPECTED_BUDGETS["io_chunk_max_bytes"]:
        raise CurrentRefreshError("chunk_limit_invalid", "SQL chunk exceeds the locked ceiling")
    marker = ("INSERT INTO `%s` VALUES " % table).encode("ascii")
    search_tail = b""
    parser: Optional[_SQLTupleParser] = None
    while True:
        chunk = stream.read(chunk_bytes)
        if chunk is None or not isinstance(chunk, (bytes, bytearray, memoryview)):
            raise CurrentRefreshError("sql_stream_invalid", "SQL stream must return bytes")
        data = bytes(chunk)
        if len(data) > chunk_bytes:
            raise CurrentRefreshError("sql_stream_overread", "SQL stream exceeded the bounded read request")
        if not data:
            break
        offset = 0
        while offset < len(data):
            if parser is None:
                combined = search_tail + data[offset:]
                position = combined.find(marker)
                if position < 0:
                    search_tail = combined[-(len(marker) - 1) :]
                    offset = len(data)
                    continue
                remainder = combined[position + len(marker) :]
                parser = _SQLTupleParser(table)
                search_tail = b""
                consumed, rows, finished = parser.feed(remainder)
                for row in rows:
                    yield row
                if finished:
                    parser = None
                    # ``remainder`` includes bytes copied from this chunk; feed
                    # only its unconsumed suffix back into the search state.
                    data = remainder[consumed:]
                    offset = 0
                else:
                    offset = len(data)
                continue
            consumed, rows, finished = parser.feed(data[offset:])
            for row in rows:
                yield row
            offset += consumed
            if finished:
                parser = None
                search_tail = b""
    if parser is not None:
        parser.require_finished()
        raise CurrentRefreshError("sql_truncated", "SQL INSERT statement lacks a terminator")


class _PrefixedReader:
    """Replay already inspected bytes before continuing the source stream."""

    def __init__(self, prefix: bytes, stream: BinaryIO) -> None:
        self.prefix = io.BytesIO(prefix)
        self.stream = stream

    def read(self, size: int = -1) -> bytes:
        if size is None or size < 0:
            size = DEFAULT_CHUNK_BYTES
        first = self.prefix.read(size)
        if len(first) == size:
            return first
        second = self.stream.read(size - len(first))
        if second is None or not isinstance(second, (bytes, bytearray, memoryview)):
            raise CurrentRefreshError("sql_stream_invalid", "SQL stream must return bytes")
        return first + bytes(second)


def _column_bound_stream(
    stream: BinaryIO, table: str, required: Sequence[str], chunk_bytes: int
) -> Tuple[Dict[str, int], BinaryIO]:
    """Bind tuple positions to the dump's own bounded CREATE TABLE declaration."""

    marker = ("INSERT INTO `%s` VALUES " % table).encode("ascii")
    buffered = bytearray()
    while marker not in buffered:
        chunk = stream.read(chunk_bytes)
        if chunk is None or not isinstance(chunk, (bytes, bytearray, memoryview)):
            raise CurrentRefreshError("sql_stream_invalid", "SQL stream must return bytes")
        value = bytes(chunk)
        if len(value) > chunk_bytes:
            raise CurrentRefreshError("sql_stream_overread", "SQL stream exceeded the bounded read request")
        if not value:
            raise CurrentRefreshError("sql_schema_missing", "SQL stream ended before a selected INSERT")
        buffered.extend(value)
        if len(buffered) > MAX_SQL_DDL_BYTES + chunk_bytes:
            raise CurrentRefreshError("sql_schema_oversize", "SQL declaration preamble exceeds its ceiling")
    declaration = re.search(
        rb"CREATE\s+TABLE(?:\s+IF\s+NOT\s+EXISTS)?\s+`"
        + table.encode("ascii")
        + rb"`\s*\((.*?)\)\s*(?:ENGINE\s*=|;)",
        bytes(buffered),
        re.IGNORECASE | re.DOTALL,
    )
    if declaration is None:
        raise CurrentRefreshError("sql_schema_missing", "selected table CREATE declaration is missing")
    names = [
        raw.decode("ascii")
        for raw in re.findall(rb"(?m)^\s*`([^`]+)`\s+", declaration.group(1))
    ]
    if not names or len(names) != len(set(names)) or len(names) > MAX_SQL_FIELDS:
        raise CurrentRefreshError("sql_schema_invalid", "SQL column declaration is empty, duplicated, or oversized")
    positions = {name: index for index, name in enumerate(names)}
    missing = [name for name in required if name not in positions]
    if missing:
        raise CurrentRefreshError("sql_schema_invalid", "required SQL columns are missing: %s" % ",".join(missing))
    return positions, _PrefixedReader(bytes(buffered), stream)


def _required_field(row: Sequence[Optional[bytes]], index: int, table: str) -> bytes:
    if index >= len(row) or row[index] is None:
        raise CurrentRefreshError("sql_row_invalid", "%s row lacks required field %d" % (table, index))
    assert row[index] is not None
    return row[index]  # type: ignore[return-value]


def _integer_field(row: Sequence[Optional[bytes]], index: int, table: str, *, positive: bool = False) -> int:
    raw = _required_field(row, index, table)
    if re.fullmatch(br"-?[0-9]+", raw) is None:
        raise CurrentRefreshError("sql_row_invalid", "%s numeric field is malformed" % table)
    value = int(raw)
    if positive and value <= 0:
        raise CurrentRefreshError("sql_row_invalid", "%s identifier must be positive" % table)
    return value


def _iter_page_rows(stream: BinaryIO, chunk_bytes: int) -> Iterator[Tuple[int, int, bytes, int]]:
    columns, bound = _column_bound_stream(
        stream,
        "page",
        ("page_id", "page_namespace", "page_title", "page_is_redirect"),
        chunk_bytes,
    )
    for row in iter_sql_tuples(bound, "page", chunk_bytes=chunk_bytes):
        if len(row) != len(columns):
            raise CurrentRefreshError("sql_row_invalid", "page tuple does not match its declared columns")
        redirect = _integer_field(row, columns["page_is_redirect"], "page")
        if redirect not in {0, 1}:
            raise CurrentRefreshError("sql_row_invalid", "page_is_redirect must be 0 or 1")
        yield (
            _integer_field(row, columns["page_id"], "page", positive=True),
            _integer_field(row, columns["page_namespace"], "page"),
            _required_field(row, columns["page_title"], "page"),
            redirect,
        )


def _iter_prop_rows(stream: BinaryIO, chunk_bytes: int) -> Iterator[Tuple[int, bytes, bytes, int]]:
    columns, bound = _column_bound_stream(
        stream,
        "page_props",
        ("pp_page", "pp_propname", "pp_value"),
        chunk_bytes,
    )
    for row in iter_sql_tuples(bound, "page_props", chunk_bytes=chunk_bytes):
        if len(row) != len(columns):
            raise CurrentRefreshError(
                "sql_row_invalid", "page_props tuple does not match its declared columns"
            )
        prop_name = _required_field(row, columns["pp_propname"], "page_props")
        if prop_name != b"wikibase_item":
            continue
        value = _required_field(row, columns["pp_value"], "page_props")
        yield (
            _integer_field(row, columns["pp_page"], "page_props", positive=True),
            prop_name,
            value,
            int(QID_RE.fullmatch(value) is not None),
        )


def _iter_redirect_rows(stream: BinaryIO, chunk_bytes: int) -> Iterator[Tuple[int, int, bytes, bytes, bytes]]:
    columns, bound = _column_bound_stream(
        stream,
        "redirect",
        ("rd_from", "rd_namespace", "rd_title"),
        chunk_bytes,
    )
    for row in iter_sql_tuples(bound, "redirect", chunk_bytes=chunk_bytes):
        if len(row) != len(columns):
            raise CurrentRefreshError(
                "sql_row_invalid", "redirect tuple does not match its declared columns"
            )
        interwiki_index = columns.get("rd_interwiki")
        fragment_index = columns.get("rd_fragment")
        interwiki = (
            row[interwiki_index]
            if interwiki_index is not None and interwiki_index < len(row) and row[interwiki_index] is not None
            else b""
        )
        fragment = (
            row[fragment_index]
            if fragment_index is not None and fragment_index < len(row) and row[fragment_index] is not None
            else b""
        )
        yield (
            _integer_field(row, columns["rd_from"], "redirect", positive=True),
            _integer_field(row, columns["rd_namespace"], "redirect"),
            _required_field(row, columns["rd_title"], "redirect"),
            interwiki,
            fragment,
        )


class _HashingReader:
    def __init__(self, descriptor: int, chunk_ceiling: int) -> None:
        self.descriptor = descriptor
        self.chunk_ceiling = chunk_ceiling
        self.sha1 = hashlib.sha1()
        self.sha256 = hashlib.sha256()
        self.total = 0

    def read(self, size: int = -1) -> bytes:
        if size is None or size < 0:
            size = self.chunk_ceiling
        size = min(size, self.chunk_ceiling)
        value = os.read(self.descriptor, size)
        self.total += len(value)
        self.sha1.update(value)
        self.sha256.update(value)
        return value


def _sqlite_schema(connection: sqlite3.Connection) -> None:
    connection.executescript(
        """
        PRAGMA page_size=4096;
        PRAGMA application_id=1212957522;
        PRAGMA user_version=1;
        PRAGMA journal_mode=DELETE;
        PRAGMA synchronous=FULL;
        -- Real six-language derivation creates several multi-million-row
        -- intermediate relations. Keeping those relations in memory crossed
        -- the independent 8 GiB process guard on the production corpus even
        -- though the host and volume had ample capacity. File-backed temp
        -- storage keeps RSS bounded; the builder's allocation-delta, staging,
        -- reserve, deadline, and cleanup guards still account for the work.
        PRAGMA temp_store=FILE;
        PRAGMA cache_size=-65536;
        PRAGMA temp.cache_size=-65536;
        PRAGMA cache_spill=ON;
        PRAGMA mmap_size=0;
        PRAGMA foreign_keys=ON;
        CREATE TABLE raw_pages(
          language TEXT NOT NULL,
          page_id INTEGER NOT NULL,
          namespace INTEGER NOT NULL,
          title BLOB NOT NULL,
          is_redirect INTEGER NOT NULL CHECK(is_redirect IN (0,1))
        );
        CREATE TABLE raw_props(
          language TEXT NOT NULL,
          page_id INTEGER NOT NULL,
          prop_name BLOB NOT NULL,
          prop_value BLOB NOT NULL,
          valid_qid INTEGER NOT NULL CHECK(valid_qid IN (0,1))
        );
        CREATE TABLE raw_redirects(
          language TEXT NOT NULL,
          source_page_id INTEGER NOT NULL,
          target_namespace INTEGER NOT NULL,
          target_title BLOB NOT NULL,
          interwiki BLOB NOT NULL,
          fragment BLOB NOT NULL
        );
        CREATE TABLE canonical_pages(
          language TEXT NOT NULL,
          qid TEXT NOT NULL,
          page_id INTEGER NOT NULL,
          namespace INTEGER NOT NULL CHECK(namespace=0),
          title BLOB NOT NULL,
          title_sha256 TEXT NOT NULL,
          PRIMARY KEY(language,qid)
        ) WITHOUT ROWID;
        CREATE UNIQUE INDEX canonical_title_identity ON canonical_pages(language,namespace,title);
        CREATE TABLE redirect_aliases(
          language TEXT NOT NULL,
          qid TEXT NOT NULL,
          alias_page_id INTEGER NOT NULL,
          alias_title BLOB NOT NULL,
          target_namespace INTEGER NOT NULL CHECK(target_namespace=0),
          target_title BLOB NOT NULL,
          resolved_canonical_title BLOB NOT NULL,
          redirect_hops INTEGER NOT NULL CHECK(redirect_hops BETWEEN 1 AND 8),
          fragment BLOB NOT NULL,
          alias_kind TEXT NOT NULL CHECK(alias_kind='wikipedia_redirect'),
          PRIMARY KEY(language,alias_page_id)
        ) WITHOUT ROWID;
        CREATE TABLE topic_edges(
          qid TEXT NOT NULL,
          source_language TEXT NOT NULL,
          target_language TEXT NOT NULL,
          source_title BLOB NOT NULL,
          target_title BLOB NOT NULL,
          relation TEXT NOT NULL CHECK(relation='interwiki_title_alignment'),
          PRIMARY KEY(qid,source_language,target_language)
        ) WITHOUT ROWID;
        CREATE TABLE quarantine(
          quarantine_id INTEGER PRIMARY KEY,
          language TEXT NOT NULL,
          category TEXT NOT NULL,
          page_id INTEGER,
          title BLOB,
          raw_value BLOB,
          details TEXT NOT NULL
        );
        CREATE TABLE coverage(
          language TEXT PRIMARY KEY,
          raw_page_rows INTEGER NOT NULL,
          unique_page_count INTEGER NOT NULL,
          namespace_zero_pages INTEGER NOT NULL,
          pages_without_qid INTEGER NOT NULL,
          excluded_non_main_pages INTEGER NOT NULL,
          canonical_pages INTEGER NOT NULL,
          redirect_aliases INTEGER NOT NULL,
          quarantined_rows INTEGER NOT NULL
        ) WITHOUT ROWID;
        CREATE TABLE snapshot_metadata(key TEXT PRIMARY KEY,value TEXT NOT NULL) WITHOUT ROWID;
        """
    )


def _require_sqlite_temp_on_stage_volume(
    connection: sqlite3.Connection, stage_dir: Path
) -> None:
    """Fail closed unless SQLite spill bytes share the measured stage volume."""

    configured = connection.execute("PRAGMA temp_store_directory").fetchone()
    candidates: List[str] = []
    if configured and isinstance(configured[0], str) and configured[0]:
        candidates.append(configured[0])
    for name in ("SQLITE_TMPDIR", "TMPDIR"):
        value = os.environ.get(name)
        if value:
            candidates.append(value)
    candidates.extend(("/var/tmp", "/usr/tmp", "/tmp", "."))
    selected: Optional[Path] = None
    for raw in candidates:
        candidate = Path(os.path.abspath(os.path.expanduser(raw)))
        try:
            details = candidate.stat()
        except OSError:
            continue
        if stat.S_ISDIR(details.st_mode) and os.access(
            str(candidate), os.W_OK | os.X_OK
        ):
            selected = candidate
            break
    if selected is None:
        raise CurrentRefreshError(
            "sqlite_temp_unavailable", "SQLite has no writable temporary directory"
        )
    try:
        stage_device = stage_dir.stat().st_dev
        temp_device = selected.stat().st_dev
    except OSError as exc:
        raise CurrentRefreshError(
            "sqlite_temp_unavailable", "SQLite temporary storage cannot be measured"
        ) from exc
    if stage_device != temp_device:
        raise CurrentRefreshError(
            "sqlite_temp_volume_mismatch",
            "SQLite temporary storage is outside the capacity-gated stage volume",
        )


def _insert_batches(
    connection: sqlite3.Connection,
    statement: str,
    rows: Iterable[Tuple[Any, ...]],
    *,
    progress: Optional[Any] = None,
) -> int:
    batch: List[Tuple[Any, ...]] = []
    count = 0
    for row in rows:
        batch.append(row)
        if len(batch) >= 1000:
            connection.executemany(statement, batch)
            count += len(batch)
            batch = []
            if progress is not None and count % 100_000 == 0:
                progress()
    if batch:
        connection.executemany(statement, batch)
        count += len(batch)
    if progress is not None:
        progress()
    return count


def _derive_snapshot(connection: sqlite3.Connection) -> None:
    connection.executescript(
        """
        BEGIN IMMEDIATE;
        CREATE INDEX raw_pages_id ON raw_pages(language,page_id);
        CREATE INDEX raw_pages_title ON raw_pages(language,namespace,title);
        CREATE INDEX raw_props_id ON raw_props(language,page_id);
        CREATE INDEX raw_redirects_id ON raw_redirects(language,source_page_id);

        CREATE TEMP TABLE bad_page_ids AS
          SELECT language,page_id FROM raw_pages GROUP BY language,page_id HAVING COUNT(*)<>1;
        CREATE INDEX bad_page_ids_key ON bad_page_ids(language,page_id);
        INSERT INTO quarantine(language,category,page_id,title,raw_value,details)
          SELECT p.language,'duplicate_page_id',p.page_id,p.title,NULL,'page_id_not_unique'
          FROM raw_pages p JOIN bad_page_ids b USING(language,page_id)
          ORDER BY p.language,p.page_id,hex(p.title);

        CREATE TEMP VIEW unique_pages AS
          SELECT p.* FROM raw_pages p
          LEFT JOIN bad_page_ids b USING(language,page_id)
          WHERE b.page_id IS NULL;

        CREATE TEMP TABLE duplicate_page_titles AS
          SELECT language,namespace,title FROM unique_pages
          GROUP BY language,namespace,title HAVING COUNT(*)<>1;
        CREATE INDEX duplicate_page_titles_key
          ON duplicate_page_titles(language,namespace,title);
        INSERT INTO quarantine(language,category,page_id,title,raw_value,details)
          SELECT p.language,'duplicate_page_title',p.page_id,p.title,NULL,
                 'numeric_namespace_and_exact_title_bytes_are_not_unique'
          FROM unique_pages p JOIN duplicate_page_titles d USING(language,namespace,title)
          ORDER BY p.language,p.namespace,hex(p.title),p.page_id;
        CREATE TEMP VIEW identity_pages AS
          SELECT p.* FROM unique_pages p
          LEFT JOIN duplicate_page_titles d USING(language,namespace,title)
          WHERE d.title IS NULL;

        CREATE TEMP TABLE prop_stats AS
          SELECT language,page_id,COUNT(*) AS prop_count,SUM(valid_qid) AS valid_count,
                 COUNT(DISTINCT hex(prop_value)) AS distinct_values
          FROM raw_props GROUP BY language,page_id;
        CREATE INDEX prop_stats_key ON prop_stats(language,page_id);

        INSERT INTO quarantine(language,category,page_id,title,raw_value,details)
          SELECT r.language,'malformed_qid',r.page_id,p.title,r.prop_value,'wikibase_item_value_is_not_a_qid'
          FROM raw_props r LEFT JOIN unique_pages p USING(language,page_id)
          WHERE r.valid_qid=0 ORDER BY r.language,r.page_id,hex(r.prop_value);
        INSERT INTO quarantine(language,category,page_id,title,raw_value,details)
          SELECT r.language,'missing_page',r.page_id,NULL,r.prop_value,'page_property_has_no_unique_page'
          FROM raw_props r LEFT JOIN unique_pages p USING(language,page_id)
          WHERE p.page_id IS NULL ORDER BY r.language,r.page_id,hex(r.prop_value);
        INSERT INTO quarantine(language,category,page_id,title,raw_value,details)
          SELECT s.language,'conflicting_page_property',s.page_id,p.title,NULL,'requires_exactly_one_valid_wikibase_item'
          FROM prop_stats s JOIN unique_pages p USING(language,page_id)
          WHERE s.prop_count<>1 OR s.valid_count<>1 OR s.distinct_values<>1
          ORDER BY s.language,s.page_id;

        CREATE TEMP TABLE candidates AS
          SELECT p.language,p.page_id,p.namespace,p.title,CAST(r.prop_value AS TEXT) AS qid
          FROM identity_pages p JOIN prop_stats s USING(language,page_id)
          JOIN raw_props r USING(language,page_id)
          WHERE p.namespace=0 AND p.is_redirect=0
            AND s.prop_count=1 AND s.valid_count=1 AND s.distinct_values=1 AND r.valid_qid=1;
        CREATE INDEX candidates_qid ON candidates(language,qid);
        CREATE INDEX candidates_title ON candidates(language,namespace,title);

        CREATE TEMP TABLE duplicate_qids AS
          SELECT language,qid FROM candidates GROUP BY language,qid HAVING COUNT(*)<>1;
        INSERT INTO quarantine(language,category,page_id,title,raw_value,details)
          SELECT c.language,'duplicate_canonical_qid',c.page_id,c.title,CAST(c.qid AS BLOB),'same_wiki_qid_has_multiple_canonical_pages'
          FROM candidates c JOIN duplicate_qids d USING(language,qid)
          ORDER BY c.language,c.qid,c.page_id;

        CREATE TEMP TABLE duplicate_titles AS
          SELECT language,namespace,title FROM candidates GROUP BY language,namespace,title HAVING COUNT(*)<>1;
        INSERT INTO quarantine(language,category,page_id,title,raw_value,details)
          SELECT c.language,'duplicate_canonical_title',c.page_id,c.title,CAST(c.qid AS BLOB),'canonical_title_identity_is_ambiguous'
          FROM candidates c JOIN duplicate_titles d USING(language,namespace,title)
          ORDER BY c.language,hex(c.title),c.page_id;

        INSERT INTO canonical_pages(language,qid,page_id,namespace,title,title_sha256)
          SELECT c.language,c.qid,c.page_id,c.namespace,c.title,lower(hex(sha256(c.title)))
          FROM candidates c
          LEFT JOIN duplicate_qids q USING(language,qid)
          LEFT JOIN duplicate_titles t USING(language,namespace,title)
          WHERE q.qid IS NULL AND t.title IS NULL
          ORDER BY c.language,c.qid;
        COMMIT;
        """
    )


def _register_sha256(connection: sqlite3.Connection) -> None:
    def sha256_sql(value: Any) -> bytes:
        if isinstance(value, str):
            raw = value.encode("utf-8")
        elif isinstance(value, bytes):
            raw = value
        else:
            raw = bytes(value)
        return hashlib.sha256(raw).digest()

    connection.create_function("sha256", 1, sha256_sql, deterministic=True)


def _derive_aliases_and_edges(connection: sqlite3.Connection) -> None:
    connection.executescript(
        """
        BEGIN IMMEDIATE;
        CREATE TEMP TABLE redirect_stats AS
          SELECT language,source_page_id,COUNT(*) AS row_count,
                 COUNT(DISTINCT printf('%d:%s:%s:%s',target_namespace,hex(target_title),hex(interwiki),hex(fragment))) AS variants
          FROM raw_redirects GROUP BY language,source_page_id;
        CREATE INDEX redirect_stats_key ON redirect_stats(language,source_page_id);

        INSERT INTO quarantine(language,category,page_id,title,raw_value,details)
          SELECT r.language,'conflicting_redirect',r.source_page_id,p.title,r.target_title,'redirect_source_has_multiple_rows'
          FROM raw_redirects r JOIN redirect_stats s USING(language,source_page_id)
          LEFT JOIN identity_pages p ON p.language=r.language AND p.page_id=r.source_page_id
          WHERE s.row_count<>1 OR s.variants<>1
          ORDER BY r.language,r.source_page_id,hex(r.target_title);

        CREATE TEMP VIEW unique_redirects AS
          SELECT r.* FROM raw_redirects r JOIN redirect_stats s USING(language,source_page_id)
          WHERE s.row_count=1 AND s.variants=1;

        INSERT INTO quarantine(language,category,page_id,title,raw_value,details)
          SELECT r.language,'missing_redirect_source',r.source_page_id,NULL,r.target_title,'redirect_row_has_no_unique_source_page'
          FROM unique_redirects r LEFT JOIN identity_pages p
            ON p.language=r.language AND p.page_id=r.source_page_id
          WHERE p.page_id IS NULL ORDER BY r.language,r.source_page_id;
        INSERT INTO quarantine(language,category,page_id,title,raw_value,details)
          SELECT r.language,'source_not_redirect',r.source_page_id,p.title,r.target_title,'page_is_redirect_is_not_one'
          FROM unique_redirects r JOIN identity_pages p
            ON p.language=r.language AND p.page_id=r.source_page_id
          WHERE p.is_redirect<>1 ORDER BY r.language,r.source_page_id;
        INSERT INTO quarantine(language,category,page_id,title,raw_value,details)
          SELECT r.language,'cross_namespace_redirect',r.source_page_id,p.title,r.target_title,'source_or_target_namespace_is_not_zero'
          FROM unique_redirects r JOIN identity_pages p
            ON p.language=r.language AND p.page_id=r.source_page_id
          WHERE p.namespace<>0 OR r.target_namespace<>0 ORDER BY r.language,r.source_page_id;
        INSERT INTO quarantine(language,category,page_id,title,raw_value,details)
          SELECT r.language,'cross_wiki_redirect',r.source_page_id,p.title,r.interwiki,'redirect_interwiki_is_not_empty'
          FROM unique_redirects r JOIN identity_pages p
            ON p.language=r.language AND p.page_id=r.source_page_id
          WHERE length(r.interwiki)>0 ORDER BY r.language,r.source_page_id;
        CREATE TEMP TABLE valid_redirect_edges AS
          SELECT r.language,r.source_page_id,p.title AS alias_title,
                 r.target_namespace,r.target_title,r.interwiki,r.fragment
          FROM unique_redirects r JOIN identity_pages p
            ON p.language=r.language AND p.page_id=r.source_page_id
          WHERE p.is_redirect=1 AND p.namespace=0 AND r.target_namespace=0 AND length(r.interwiki)=0;
        CREATE INDEX valid_redirect_edges_source ON valid_redirect_edges(language,source_page_id);
        CREATE INDEX valid_redirect_edges_target ON valid_redirect_edges(language,target_namespace,target_title);

        CREATE TEMP TABLE redirect_walks AS
          WITH RECURSIVE walk(
            language,origin_page_id,alias_title,immediate_target_title,fragment,
            current_title,depth,page_path,cycle
          ) AS (
            SELECT e.language,e.source_page_id,e.alias_title,e.target_title,e.fragment,
                   e.target_title,1,printf(',%d,',e.source_page_id),0
            FROM valid_redirect_edges e
            UNION ALL
            SELECT w.language,w.origin_page_id,w.alias_title,w.immediate_target_title,w.fragment,
                   next.target_title,w.depth+1,
                   w.page_path || printf('%d,',target_page.page_id),
                   CASE WHEN instr(w.page_path,printf(',%d,',target_page.page_id))>0 THEN 1 ELSE 0 END
            FROM walk w
            JOIN identity_pages target_page
              ON target_page.language=w.language AND target_page.namespace=0
             AND target_page.title=w.current_title AND target_page.is_redirect=1
            JOIN valid_redirect_edges next
              ON next.language=w.language AND next.source_page_id=target_page.page_id
            WHERE w.depth<8 AND w.cycle=0
          )
          SELECT * FROM walk;
        CREATE INDEX redirect_walks_origin ON redirect_walks(language,origin_page_id,depth);

        CREATE TEMP TABLE resolved_redirects AS
          SELECT w.language,w.origin_page_id,w.alias_title,w.immediate_target_title,
                 w.fragment,w.depth,c.qid,c.title AS resolved_title
          FROM redirect_walks w JOIN canonical_pages c
            ON c.language=w.language AND c.namespace=0 AND c.title=w.current_title
          WHERE w.cycle=0;
        CREATE INDEX resolved_redirects_origin ON resolved_redirects(language,origin_page_id);

        INSERT INTO quarantine(language,category,page_id,title,raw_value,details)
          SELECT e.language,
                 CASE
                   WHEN EXISTS(
                     SELECT 1 FROM redirect_walks w
                     WHERE w.language=e.language AND w.origin_page_id=e.source_page_id AND w.cycle=1
                   ) THEN 'cyclic_redirect'
                   WHEN EXISTS(
                     SELECT 1 FROM redirect_walks w JOIN identity_pages p
                       ON p.language=w.language AND p.namespace=0 AND p.title=w.current_title
                     JOIN valid_redirect_edges next
                       ON next.language=p.language AND next.source_page_id=p.page_id
                     WHERE w.language=e.language AND w.origin_page_id=e.source_page_id
                       AND w.depth=8 AND w.cycle=0 AND p.is_redirect=1
                   ) THEN 'over_budget_redirect'
                   ELSE 'broken_redirect'
                 END,
                 e.source_page_id,e.alias_title,e.target_title,
                 'redirect_did_not_resolve_to_a_unique_canonical_namespace_zero_page'
          FROM valid_redirect_edges e
          LEFT JOIN resolved_redirects resolved
            ON resolved.language=e.language AND resolved.origin_page_id=e.source_page_id
          WHERE resolved.origin_page_id IS NULL
          ORDER BY e.language,e.source_page_id;

        INSERT INTO redirect_aliases(
          language,qid,alias_page_id,alias_title,target_namespace,target_title,
          resolved_canonical_title,redirect_hops,fragment,alias_kind
        )
          SELECT r.language,r.qid,r.origin_page_id,r.alias_title,0,
                 r.immediate_target_title,r.resolved_title,r.depth,r.fragment,'wikipedia_redirect'
          FROM resolved_redirects r
          ORDER BY r.language,r.origin_page_id;

        INSERT INTO topic_edges(qid,source_language,target_language,source_title,target_title,relation)
          SELECT source.qid,source.language,target.language,source.title,target.title,'interwiki_title_alignment'
          FROM canonical_pages source JOIN canonical_pages target ON target.qid=source.qid
          WHERE source.language<>target.language
          ORDER BY source.qid,source.language,target.language;
        COMMIT;
        """
    )


def _coverage(connection: sqlite3.Connection) -> None:
    connection.execute("BEGIN IMMEDIATE")
    try:
        for language in LANGUAGES:
            values = connection.execute(
                """
                SELECT
                  (SELECT COUNT(*) FROM raw_pages WHERE language=?),
                  (SELECT COUNT(*) FROM unique_pages WHERE language=?),
                  (SELECT COUNT(*) FROM unique_pages WHERE language=? AND namespace=0),
                  (SELECT COUNT(*) FROM unique_pages p LEFT JOIN prop_stats s
                     ON s.language=p.language AND s.page_id=p.page_id
                     WHERE p.language=? AND s.page_id IS NULL),
                  (SELECT COUNT(*) FROM unique_pages p
                     WHERE p.language=? AND p.namespace<>0),
                  (SELECT COUNT(*) FROM canonical_pages WHERE language=?),
                  (SELECT COUNT(*) FROM redirect_aliases WHERE language=?),
                  (SELECT COUNT(*) FROM quarantine WHERE language=?)
                """,
                (language,) * 8,
            ).fetchone()
            connection.execute(
                "INSERT INTO coverage VALUES (?,?,?,?,?,?,?,?,?)",
                (language,) + tuple(int(item) for item in values),
            )
        connection.execute("COMMIT")
    except Exception:
        if connection.in_transaction:
            connection.execute("ROLLBACK")
        raise


def _semantic_digest(connection: sqlite3.Connection, header: Mapping[str, Any]) -> str:
    digest = hashlib.sha256()
    digest.update((canonical_json(header) + "\n").encode("utf-8"))
    selections = (
        (
            "canonical_pages",
            "SELECT language,qid,page_id,namespace,hex(title),title_sha256 FROM canonical_pages ORDER BY language,qid,page_id",
        ),
        (
            "redirect_aliases",
            "SELECT language,qid,alias_page_id,hex(alias_title),target_namespace,hex(target_title),hex(resolved_canonical_title),redirect_hops,hex(fragment),alias_kind FROM redirect_aliases ORDER BY language,alias_page_id",
        ),
        (
            "topic_edges",
            "SELECT qid,source_language,target_language,hex(source_title),hex(target_title),relation FROM topic_edges ORDER BY qid,source_language,target_language",
        ),
        (
            "coverage",
            "SELECT * FROM coverage ORDER BY language",
        ),
        (
            "quarantine",
            "SELECT language,category,page_id,hex(title),hex(raw_value),details FROM quarantine ORDER BY language,category,coalesce(page_id,-1),hex(title),hex(raw_value),details",
        ),
    )
    for name, statement in selections:
        digest.update((name + "\n").encode("ascii"))
        for row in connection.execute(statement):
            digest.update((canonical_json(list(row)) + "\n").encode("utf-8"))
    return digest.hexdigest()


def _schema_fingerprint(connection: sqlite3.Connection) -> str:
    rows = [
        list(row)
        for row in connection.execute(
            "SELECT type,name,tbl_name,sql FROM sqlite_master "
            "WHERE name NOT LIKE 'sqlite_%' ORDER BY type,name,tbl_name,sql"
        )
    ]
    return _sha256_json(rows)


SNAPSHOT_RECEIPT_FIELDS = frozenset(
    {
        "schema",
        "snapshot_id",
        "decision_id",
        "snapshot_date",
        "synthetic_fixture",
        "production_current_coverage_claimed",
        "artifact_record_count",
        "artifact_manifest_digest",
        "artifact_bindings",
        "dumpstatus_record_count",
        "dumpstatus_manifest_digest",
        "dumpstatus_bindings",
        "semantic_digest",
        "database_bytes",
        "database_sha256",
        "sqlite_application_id",
        "sqlite_user_version",
        "schema_fingerprint",
        "truth_state",
        "queryable",
        "activation_performed",
        "backup_verified",
        "restore_verified",
        "relation",
        "qid_role",
        "missing_relation",
        "forbidden_inferences",
        "license_provenance",
        "counts",
        "directed_pair_counts",
        "measured_vi_ko",
        "claim_limit",
        "receipt_digest",
    }
)


def _snapshot_semantic_header(receipt: Mapping[str, Any]) -> Dict[str, Any]:
    return {
        "decision_id": receipt.get("decision_id"),
        "snapshot_date": receipt.get("snapshot_date"),
        "synthetic_fixture": receipt.get("synthetic_fixture"),
        "artifact_manifest_digest": receipt.get("artifact_manifest_digest"),
        "dumpstatus_manifest_digest": receipt.get("dumpstatus_manifest_digest"),
        "relation": receipt.get("relation"),
        "qid_role": receipt.get("qid_role"),
        "missing_relation": receipt.get("missing_relation"),
        "forbidden_inferences": receipt.get("forbidden_inferences"),
    }


def _validate_snapshot_receipt_contract(receipt: Mapping[str, Any]) -> None:
    if set(receipt) != SNAPSHOT_RECEIPT_FIELDS:
        raise CurrentRefreshError("snapshot_receipt_invalid", "snapshot receipt fields are not closed")
    synthetic = receipt.get("synthetic_fixture")
    digest = receipt.get("semantic_digest")
    if not isinstance(synthetic, bool) or not isinstance(digest, str) or HEX64_RE.fullmatch(digest) is None:
        raise CurrentRefreshError("snapshot_receipt_invalid", "snapshot receipt identity is malformed")
    expected_license = {
        "source_terms_url": None
        if synthetic
        else "https://foundation.wikimedia.org/wiki/Policy:Terms_of_Use",
        "current_snapshot_relabelled_cc0": False,
        "redistribution_requires_separate_rights_gate": not synthetic,
        "synthetic_fixture": synthetic,
    }
    expected_claim = (
        "synthetic_parser_and_custody_proof_only_not_live_coverage_lexical_truth_or_pedagogy"
        if synthetic
        else "staged_topic_alignment_only_not_backup_restore_activation_lexical_gap_or_learning_card"
    )
    if (
        receipt.get("schema") != SNAPSHOT_RECEIPT_SCHEMA
        or receipt.get("receipt_digest") != _receipt_digest(receipt)
        or receipt.get("snapshot_id")
        != "urn:hapa:language:wikidict-current-snapshot:sha256:" + digest
        or receipt.get("decision_id") != DECISION_ID
        or receipt.get("snapshot_date") != SNAPSHOT_DATE
        or receipt.get("production_current_coverage_claimed") is not False
        or receipt.get("artifact_record_count") != MANIFEST_RECORDS
        or receipt.get("truth_state") != "current_staged"
        or receipt.get("queryable") is not True
        or receipt.get("activation_performed") is not False
        or receipt.get("backup_verified") is not False
        or receipt.get("restore_verified") is not False
        or receipt.get("relation") != RELATION
        or receipt.get("qid_role") != QID_ROLE
        or receipt.get("missing_relation") != MISSING_RELATION
        or receipt.get("forbidden_inferences") != list(FORBIDDEN_INFERENCES)
        or receipt.get("license_provenance") != expected_license
        or receipt.get("claim_limit") != expected_claim
        or receipt.get("sqlite_application_id") != SQLITE_APPLICATION_ID
        or receipt.get("sqlite_user_version") != SQLITE_USER_VERSION
    ):
        raise CurrentRefreshError("snapshot_receipt_invalid", "snapshot receipt truth or identity binding drifted")
    for name in ("database_sha256", "schema_fingerprint", "artifact_manifest_digest"):
        value = receipt.get(name)
        if not isinstance(value, str) or HEX64_RE.fullmatch(value) is None:
            raise CurrentRefreshError("snapshot_receipt_invalid", "%s is not a SHA-256" % name)
    database_bytes = receipt.get("database_bytes")
    if isinstance(database_bytes, bool) or not isinstance(database_bytes, int) or database_bytes <= 0:
        raise CurrentRefreshError("snapshot_receipt_invalid", "snapshot database byte length is invalid")

    artifacts = receipt.get("artifact_bindings")
    artifact_fields = {
        "language",
        "table",
        "snapshot_date",
        "source_url",
        "bytes",
        "official_sha1",
        "local_sha256",
        "receipt_digest",
    }
    if not isinstance(artifacts, list) or len(artifacts) != MANIFEST_RECORDS:
        raise CurrentRefreshError("snapshot_receipt_invalid", "snapshot artifact closure is incomplete")
    seen = set()
    locked_rows = {
        (row["language"], row["table"]): row
        for row in _validated_artifact_rows(load_refresh_decision())
    }
    for binding in artifacts:
        if not isinstance(binding, Mapping) or set(binding) != artifact_fields:
            raise CurrentRefreshError("snapshot_receipt_invalid", "snapshot artifact binding fields are not closed")
        key = (binding.get("language"), binding.get("table"))
        if key in seen or key not in {(language, table) for language in LANGUAGES for table in TABLES}:
            raise CurrentRefreshError("snapshot_receipt_invalid", "snapshot artifact closure is duplicated or unknown")
        seen.add(key)
        if binding.get("snapshot_date") != SNAPSHOT_DATE:
            raise CurrentRefreshError("snapshot_receipt_invalid", "snapshot artifact date drifted")
        for name in ("local_sha256", "receipt_digest"):
            value = binding.get(name)
            if not isinstance(value, str) or HEX64_RE.fullmatch(value) is None:
                raise CurrentRefreshError("snapshot_receipt_invalid", "snapshot artifact digest is invalid")
        sha1 = binding.get("official_sha1")
        if not isinstance(sha1, str) or HEX40_RE.fullmatch(sha1) is None:
            raise CurrentRefreshError("snapshot_receipt_invalid", "snapshot artifact SHA-1 is invalid")
        if not synthetic:
            locked = locked_rows[key]
            if (
                binding.get("source_url") != locked["url"]
                or binding.get("bytes") != locked["bytes"]
                or binding.get("official_sha1") != locked["official_sha1"]
            ):
                raise CurrentRefreshError("snapshot_receipt_invalid", "production artifact binding drifted")
        elif not isinstance(binding.get("source_url"), str) or not binding["source_url"].startswith("fixture://"):
            raise CurrentRefreshError("snapshot_receipt_invalid", "synthetic artifact source is not fixture-scoped")
    if seen != {(language, table) for language in LANGUAGES for table in TABLES}:
        raise CurrentRefreshError("snapshot_receipt_invalid", "snapshot artifact closure is incomplete")
    if artifacts != sorted(artifacts, key=lambda item: (item["language"], item["table"])):
        raise CurrentRefreshError("snapshot_receipt_invalid", "snapshot artifact bindings are not deterministic")
    if receipt.get("artifact_manifest_digest") != _sha256_json(artifacts):
        raise CurrentRefreshError("snapshot_receipt_invalid", "snapshot artifact manifest digest drifted")

    dumpstatus = receipt.get("dumpstatus_bindings")
    dumpstatus_digest = receipt.get("dumpstatus_manifest_digest")
    if synthetic:
        if receipt.get("dumpstatus_record_count") != 0 or dumpstatus != [] or dumpstatus_digest is not None:
            raise CurrentRefreshError("snapshot_receipt_invalid", "synthetic snapshot carries production dumpstatus claims")
    else:
        dump_fields = {
            "language",
            "snapshot_date",
            "source_url",
            "bytes",
            "pinned_source_sha256",
            "local_sha256",
            "receipt_digest",
        }
        locked_dump = {
            row["language"]: row for row in _validated_dumpstatus_rows(load_refresh_decision())
        }
        if receipt.get("dumpstatus_record_count") != 6 or not isinstance(dumpstatus, list) or len(dumpstatus) != 6:
            raise CurrentRefreshError("snapshot_receipt_invalid", "production dumpstatus closure is incomplete")
        dump_seen = set()
        for binding in dumpstatus:
            if not isinstance(binding, Mapping) or set(binding) != dump_fields:
                raise CurrentRefreshError("snapshot_receipt_invalid", "dumpstatus binding fields are not closed")
            language = binding.get("language")
            if language not in LANGUAGES or language in dump_seen:
                raise CurrentRefreshError("snapshot_receipt_invalid", "dumpstatus language closure is invalid")
            dump_seen.add(language)
            locked = locked_dump[language]
            if (
                binding.get("snapshot_date") != SNAPSHOT_DATE
                or binding.get("source_url") != locked["url"]
                or binding.get("bytes") != locked["observed_bytes"]
                or binding.get("pinned_source_sha256") != locked["observed_sha256"]
                or binding.get("local_sha256") != locked["observed_sha256"]
            ):
                raise CurrentRefreshError("snapshot_receipt_invalid", "dumpstatus exact-byte binding drifted")
            value = binding.get("receipt_digest")
            if not isinstance(value, str) or HEX64_RE.fullmatch(value) is None:
                raise CurrentRefreshError("snapshot_receipt_invalid", "dumpstatus receipt digest is invalid")
        if dump_seen != set(LANGUAGES) or dumpstatus_digest != _sha256_json(dumpstatus):
            raise CurrentRefreshError("snapshot_receipt_invalid", "dumpstatus manifest digest drifted")
        if dumpstatus != sorted(dumpstatus, key=lambda item: item["language"]):
            raise CurrentRefreshError("snapshot_receipt_invalid", "dumpstatus bindings are not deterministic")

    counts = receipt.get("counts")
    if not isinstance(counts, Mapping) or set(counts) != {
        "canonical_pages",
        "wikipedia_redirect_aliases",
        "directed_topic_edges",
        "quarantine_rows",
    }:
        raise CurrentRefreshError("snapshot_receipt_invalid", "snapshot count fields are not closed")
    if any(isinstance(value, bool) or not isinstance(value, int) or value < 0 for value in counts.values()):
        raise CurrentRefreshError("snapshot_receipt_invalid", "snapshot counts are invalid")
    pairs = receipt.get("directed_pair_counts")
    expected_pairs = {
        source + ">" + target
        for source in LANGUAGES
        for target in LANGUAGES
        if source != target
    }
    if not isinstance(pairs, Mapping) or set(pairs) != expected_pairs or any(
        isinstance(value, bool) or not isinstance(value, int) or value < 0 for value in pairs.values()
    ):
        raise CurrentRefreshError("snapshot_receipt_invalid", "snapshot directed-pair counts are invalid")
    if receipt.get("measured_vi_ko") != {"vi>ko": pairs["vi>ko"], "ko>vi": pairs["ko>vi"]}:
        raise CurrentRefreshError("snapshot_receipt_invalid", "snapshot vi-ko measurement drifted")


def _verify_snapshot_semantics(
    connection: sqlite3.Connection, receipt: Mapping[str, Any], root: Path
) -> None:
    _validate_snapshot_receipt_contract(receipt)
    semantic_digest = str(receipt["semantic_digest"])
    if (
        root.name != semantic_digest
        or root.parent.name != semantic_digest[:2]
        or root.parent.parent.name != "sha256"
        or root.parent.parent.parent.name != "snapshots"
        or root.parent.is_symlink()
        or root.parent.parent.is_symlink()
        or root.parent.parent.parent.is_symlink()
    ):
        raise CurrentRefreshError("snapshot_path_invalid", "snapshot path is not its semantic content address")
    metadata = {
        str(row[0]): str(row[1])
        for row in connection.execute("SELECT key,value FROM snapshot_metadata ORDER BY key")
    }
    expected_metadata = {
        "schema": SNAPSHOT_RECEIPT_SCHEMA,
        "semantic_digest": semantic_digest,
        "relation": RELATION,
        "qid_role": QID_ROLE,
    }
    if metadata != expected_metadata:
        raise CurrentRefreshError("snapshot_semantic_invalid", "snapshot metadata differs from its receipt")
    observed_semantic = _semantic_digest(connection, _snapshot_semantic_header(receipt))
    if observed_semantic != semantic_digest:
        raise CurrentRefreshError("snapshot_semantic_invalid", "snapshot logical rows differ from their content address")
    observed_counts = {
        "canonical_pages": int(connection.execute("SELECT COUNT(*) FROM canonical_pages").fetchone()[0]),
        "wikipedia_redirect_aliases": int(connection.execute("SELECT COUNT(*) FROM redirect_aliases").fetchone()[0]),
        "directed_topic_edges": int(connection.execute("SELECT COUNT(*) FROM topic_edges").fetchone()[0]),
        "quarantine_rows": int(connection.execute("SELECT COUNT(*) FROM quarantine").fetchone()[0]),
    }
    if observed_counts != receipt.get("counts"):
        raise CurrentRefreshError("snapshot_semantic_invalid", "snapshot counts differ from logical rows")
    observed_pairs: Dict[str, int] = {}
    for source in LANGUAGES:
        for target in LANGUAGES:
            if source != target:
                observed_pairs[source + ">" + target] = int(
                    connection.execute(
                        "SELECT COUNT(*) FROM topic_edges WHERE source_language=? AND target_language=?",
                        (source, target),
                    ).fetchone()[0]
                )
    if observed_pairs != receipt.get("directed_pair_counts"):
        raise CurrentRefreshError("snapshot_semantic_invalid", "snapshot pair counts differ from logical rows")


def _file_sha256(
    path: Path,
    chunk_bytes: int = DEFAULT_CHUNK_BYTES,
    *,
    progress: Optional[Any] = None,
) -> Tuple[int, str]:
    descriptor = _open_regular(path, os.O_RDONLY)
    try:
        digest = hashlib.sha256()
        total = 0
        while True:
            chunk = os.read(descriptor, chunk_bytes)
            if not chunk:
                break
            total += len(chunk)
            digest.update(chunk)
            if progress is not None:
                progress()
        return total, digest.hexdigest()
    finally:
        os.close(descriptor)


def _managed_tree_bytes(root: Path, maximum_entries: int = 10_000) -> int:
    total = 0
    entries = 0
    for directory, names, files in os.walk(str(root), topdown=True, followlinks=False):
        directory_path = Path(directory)
        for name in list(names):
            candidate = directory_path / name
            details = candidate.lstat()
            entries += 1
            if entries > maximum_entries or not stat.S_ISDIR(details.st_mode) or candidate.is_symlink():
                raise CurrentRefreshError("unsafe_managed_path", "staging tree contains an unsafe directory")
        for name in files:
            candidate = directory_path / name
            details = candidate.lstat()
            entries += 1
            if (
                entries > maximum_entries
                or not stat.S_ISREG(details.st_mode)
                or details.st_nlink != 1
            ):
                raise CurrentRefreshError("unsafe_managed_file", "staging tree contains an unsafe file")
            total += int(details.st_size)
    return total


def _managed_tree_allocations(
    root: Path, maximum_entries: int = 10_000
) -> Dict[Tuple[int, int], int]:
    """Return file-block allocations owned by visible staging members."""

    result: Dict[Tuple[int, int], int] = {}
    entries = 0
    for directory, names, files in os.walk(str(root), topdown=True, followlinks=False):
        directory_path = Path(directory)
        for name in list(names):
            details = (directory_path / name).lstat()
            entries += 1
            if entries > maximum_entries or not stat.S_ISDIR(details.st_mode):
                raise CurrentRefreshError(
                    "unsafe_managed_path", "staging tree contains an unsafe directory"
                )
        for name in files:
            details = (directory_path / name).lstat()
            entries += 1
            if (
                entries > maximum_entries
                or not stat.S_ISREG(details.st_mode)
                or details.st_nlink != 1
            ):
                raise CurrentRefreshError(
                    "unsafe_managed_file", "staging tree contains an unsafe file"
                )
            result[(int(details.st_dev), int(details.st_ino))] = (
                int(getattr(details, "st_blocks", 0)) * 512
            )
    return result


def _writable_process_file_allocations(
    filesystem_device: int,
) -> Dict[Tuple[int, int], int]:
    """Measure writable process FDs, including unlinked SQLite temp files."""

    descriptor_root = Path("/proc/self/fd")
    if not descriptor_root.is_dir():
        descriptor_root = Path("/dev/fd")
    if not descriptor_root.is_dir():
        raise CurrentRefreshError(
            "operation_allocation_unavailable",
            "writable process file descriptors cannot be enumerated",
        )
    result: Dict[Tuple[int, int], int] = {}
    try:
        names = list(descriptor_root.iterdir())
    except OSError as exc:
        raise CurrentRefreshError(
            "operation_allocation_unavailable",
            "writable process file descriptors cannot be enumerated",
        ) from exc
    for entry in names:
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
            flags & os.O_ACCMODE == os.O_RDONLY
            or not stat.S_ISREG(details.st_mode)
            or int(details.st_dev) != filesystem_device
        ):
            continue
        result[(int(details.st_dev), int(details.st_ino))] = (
            int(getattr(details, "st_blocks", 0)) * 512
        )
    return result


class CurrentRefreshBuilder:
    """Stream a verified 18-artifact closure into an immutable staged graph."""

    def __init__(
        self,
        state_root: Union[str, Path],
        *,
        decision_path: Optional[Union[str, Path]] = None,
        chunk_bytes: int = DEFAULT_CHUNK_BYTES,
        capacity_control_root: Optional[Union[str, Path]] = None,
    ) -> None:
        self.decision_path = decision_path
        self.decision = load_refresh_decision(decision_path)
        self.vault = ResumableArtifactVault(
            state_root,
            chunk_bytes=chunk_bytes,
            capacity_control_root=capacity_control_root,
        )
        self.chunk_bytes = chunk_bytes
        self.snapshots = _private_directory(self.vault.root / "snapshots" / "sha256")
        self.staging = _private_directory(self.vault.root / "snapshot-staging")

    def _validate_closure(
        self, receipts: Sequence[Mapping[str, Any]], synthetic_fixture: bool
    ) -> Tuple[List[Tuple[AcquisitionSpec, Dict[str, Any]]], List[Dict[str, Any]]]:
        if len(receipts) != MANIFEST_RECORDS:
            raise CurrentRefreshError("artifact_closure_incomplete", "builder requires exactly 18 artifact receipts")
        expected_rows = {
            (row["language"], row["table"]): row for row in _validated_artifact_rows(self.decision)
        }
        closure: List[Tuple[AcquisitionSpec, Dict[str, Any]]] = []
        bindings: List[Dict[str, Any]] = []
        seen = set()
        snapshot_dates = set()
        for raw_receipt in receipts:
            receipt = dict(raw_receipt)
            spec_raw = receipt.get("spec")
            if not isinstance(spec_raw, Mapping):
                raise CurrentRefreshError("artifact_receipt_invalid", "artifact receipt lacks a spec")
            try:
                spec = AcquisitionSpec(**dict(spec_raw))
            except TypeError as exc:
                raise CurrentRefreshError("artifact_receipt_invalid", "artifact receipt spec fields are invalid") from exc
            spec.validate()
            key = (spec.language, spec.table)
            if spec.table not in TABLES or key in seen:
                raise CurrentRefreshError("artifact_closure_invalid", "artifact closure has duplicate or unsupported members")
            seen.add(key)
            snapshot_dates.add(spec.snapshot_date)
            if spec.synthetic is not synthetic_fixture:
                raise CurrentRefreshError("artifact_closure_invalid", "synthetic and production receipts cannot be mixed")
            if not synthetic_fixture:
                expected = _artifact_spec(expected_rows[key]) if key in expected_rows else None
                if expected is None or spec != expected:
                    raise CurrentRefreshError("artifact_closure_drift", "production artifact differs from the exact lock")
            if (
                receipt.get("schema") != ACQUISITION_RECEIPT_SCHEMA
                or receipt.get("spec") != spec.as_dict()
                or receipt.get("verified") is not True
                or receipt.get("queryable") is not True
                or receipt.get("receipt_digest") != _receipt_digest(receipt)
            ):
                raise CurrentRefreshError("artifact_receipt_invalid", "artifact receipt integrity failed")
            local_sha256 = receipt.get("local_sha256")
            if not isinstance(local_sha256, str) or HEX64_RE.fullmatch(local_sha256) is None:
                raise CurrentRefreshError("artifact_receipt_invalid", "artifact receipt lacks local SHA-256")
            self.vault._verify_object(local_sha256, spec.expected_bytes)
            closure.append((spec, receipt))
            bindings.append(
                {
                    "language": spec.language,
                    "table": spec.table,
                    "snapshot_date": spec.snapshot_date,
                    "source_url": spec.source_url,
                    "bytes": spec.expected_bytes,
                    "official_sha1": spec.expected_sha1,
                    "local_sha256": local_sha256,
                    "receipt_digest": receipt["receipt_digest"],
                }
            )
        if seen != {(language, table) for language in LANGUAGES for table in TABLES}:
            raise CurrentRefreshError("artifact_closure_incomplete", "six-language table closure is incomplete")
        if snapshot_dates != {SNAPSHOT_DATE}:
            raise CurrentRefreshError(
                "artifact_closure_drift", "all 18 artifacts must share the ADR-locked dated snapshot"
            )
        return sorted(closure, key=lambda item: (item[0].language, item[0].table)), sorted(
            bindings, key=lambda item: (item["language"], item["table"])
        )

    def _validate_dumpstatus_closure(
        self, receipts: Optional[Sequence[Mapping[str, Any]]], synthetic_fixture: bool
    ) -> List[Dict[str, Any]]:
        if synthetic_fixture:
            if receipts:
                raise CurrentRefreshError(
                    "dumpstatus_closure_invalid",
                    "synthetic fixtures cannot impersonate production dumpstatus custody",
                )
            return []
        if receipts is None or len(receipts) != len(LANGUAGES):
            raise CurrentRefreshError(
                "dumpstatus_closure_incomplete", "all six exact dated dumpstatus receipts are required"
            )
        acquirer = CurrentDumpAcquirer(
            self.vault.state_root,
            decision_path=self.decision_path,
            chunk_bytes=self.chunk_bytes,
        )
        bindings: List[Dict[str, Any]] = []
        seen = set()
        for raw in receipts:
            spec_value = raw.get("spec") if isinstance(raw, Mapping) else None
            language = spec_value.get("language") if isinstance(spec_value, Mapping) else None
            if language not in LANGUAGES or language in seen:
                raise CurrentRefreshError(
                    "dumpstatus_closure_invalid", "dumpstatus receipt language closure is invalid"
                )
            seen.add(language)
            expected_spec = acquirer.dumpstatus_specs[str(language)]
            verified = acquirer.vault.verified_receipt(expected_spec)
            if verified is None or verified != dict(raw):
                raise CurrentRefreshError(
                    "dumpstatus_receipt_invalid", "dumpstatus receipt differs from verified local custody"
                )
            acquirer._validate_dumpstatus(str(language), verified)
            bindings.append(
                {
                    "language": language,
                    "snapshot_date": SNAPSHOT_DATE,
                    "source_url": expected_spec.source_url,
                    "bytes": expected_spec.expected_bytes,
                    "pinned_source_sha256": expected_spec.expected_sha256,
                    "local_sha256": verified["local_sha256"],
                    "receipt_digest": verified["receipt_digest"],
                }
            )
        if seen != set(LANGUAGES):
            raise CurrentRefreshError(
                "dumpstatus_closure_incomplete", "dumpstatus language closure is incomplete"
            )
        return sorted(bindings, key=lambda item: item["language"])

    def build(
        self,
        receipts: Sequence[Mapping[str, Any]],
        *,
        synthetic_fixture: bool = False,
        dumpstatus_receipts: Optional[Sequence[Mapping[str, Any]]] = None,
    ) -> Dict[str, Any]:
        """Build under one renewable device reservation in production."""

        if synthetic_fixture:
            return self._build(
                receipts,
                synthetic_fixture=True,
                dumpstatus_receipts=dumpstatus_receipts,
                capacity_lease=None,
            )
        report = capacity_preflight(self.vault.state_root, self.decision_path)
        if not report["ok"]:
            raise CurrentRefreshError(
                "capacity_blocked",
                "current host is below one or more locked production build gates",
            )
        build_peak = (
            EXPECTED_BUDGETS["staging_temp_max_bytes"]
            + EXPECTED_BUDGETS["final_index_max_bytes"]
        )
        try:
            reservation = CapacityReservationCoordinator(
                self.vault.capacity_control_root,
                create_registry=True,
            ).acquire(
                target_path=self.staging,
                operation_id="wikidict-current-build-" + uuid.uuid4().hex,
                operation_type="wikidict_current_build",
                build_peak_bytes=build_peak,
                untouched_reserve_bytes=EXPECTED_BUDGETS["operating_reserve_bytes"],
                idempotency_key="wikidict-current-build:" + uuid.uuid4().hex,
            )
            with reservation:
                return self._build(
                    receipts,
                    synthetic_fixture=False,
                    dumpstatus_receipts=dumpstatus_receipts,
                    capacity_lease=reservation,
                    capacity_close=reservation.close,
                )
        except CapacityReservationError as exc:
            raise _translate_capacity_error(exc) from exc

    def _build(
        self,
        receipts: Sequence[Mapping[str, Any]],
        *,
        synthetic_fixture: bool = False,
        dumpstatus_receipts: Optional[Sequence[Mapping[str, Any]]] = None,
        capacity_lease: Optional[CapacityReservation] = None,
        capacity_close: Optional[Callable[[], Mapping[str, Any]]] = None,
    ) -> Dict[str, Any]:
        closure, bindings = self._validate_closure(receipts, synthetic_fixture)
        dumpstatus_bindings = self._validate_dumpstatus_closure(
            dumpstatus_receipts, synthetic_fixture
        )
        transform_started = time.monotonic()
        stage_device = int(self.staging.stat().st_dev)
        baseline_writable_files = (
            set(_writable_process_file_allocations(stage_device))
            if capacity_lease is not None
            else set()
        )
        stage_dir = _private_directory(self.staging / uuid.uuid4().hex)
        stage_identity = _path_identity(stage_dir, kind="directory")
        database = stage_dir / "graph.sqlite3"

        def require_runtime_budget(
            *, final: bool = False, managed_root: Optional[Path] = None
        ) -> None:
            if capacity_lease is not None:
                try:
                    capacity_lease.check()
                except CapacityReservationError as exc:
                    raise _translate_capacity_error(exc) from exc
            elapsed = time.monotonic() - transform_started
            if elapsed > EXPECTED_BUDGETS["transform_max_seconds"]:
                raise CurrentRefreshError(
                    "transform_deadline_exceeded", "builder exceeded the locked transform deadline"
                )
            rss = _current_rss_bytes()
            if rss is None or rss > EXPECTED_BUDGETS["process_rss_max_bytes"]:
                raise CurrentRefreshError(
                    "process_rss_exceeded", "builder cannot prove the locked RSS ceiling"
                )
            selected_root = stage_dir if managed_root is None else managed_root
            stage_bytes = _managed_tree_bytes(selected_root)
            current_free = shutil.disk_usage(str(selected_root)).free
            ceiling = (
                EXPECTED_BUDGETS["final_index_max_bytes"]
                if final
                else EXPECTED_BUDGETS["staging_temp_max_bytes"]
                + EXPECTED_BUDGETS["final_index_max_bytes"]
            )
            if stage_bytes > ceiling:
                raise CurrentRefreshError(
                    "builder_disk_budget_exceeded",
                    "builder-owned staged SQLite bytes exceed the locked disk ceiling",
                )
            if capacity_lease is not None:
                owned = _managed_tree_allocations(selected_root)
                process_files = _writable_process_file_allocations(stage_device)
                for identity, allocated in process_files.items():
                    if identity not in baseline_writable_files:
                        owned[identity] = max(owned.get(identity, 0), allocated)
                if sum(owned.values()) > ceiling:
                    raise CurrentRefreshError(
                        "builder_allocation_budget_exceeded",
                        "builder-owned file blocks, including hidden SQLite temp files, exceed the reserved peak",
                    )
            if current_free < EXPECTED_BUDGETS["operating_reserve_bytes"]:
                raise CurrentRefreshError(
                    "builder_reserve_exceeded", "builder crossed the locked operating reserve"
                )

        connection = sqlite3.connect(str(database), isolation_level=None)
        progress_failure: List[CurrentRefreshError] = []

        def sqlite_progress() -> int:
            try:
                require_runtime_budget()
            except CurrentRefreshError as exc:
                if not progress_failure:
                    progress_failure.append(exc)
                return 1
            return 0

        connection.set_progress_handler(sqlite_progress, SQLITE_PROGRESS_OPCODES)
        try:
            _register_sha256(connection)
            _sqlite_schema(connection)
            _require_sqlite_temp_on_stage_volume(connection, stage_dir)
            for spec, receipt in closure:
                connection.execute("BEGIN IMMEDIATE")
                digest = str(receipt["local_sha256"])
                path = self.vault.object_path(digest)
                descriptor = _open_regular(path, os.O_RDONLY)
                reader = _HashingReader(descriptor, self.chunk_bytes)
                try:
                    with gzip.GzipFile(fileobj=reader, mode="rb") as expanded:
                        if spec.table == "page":
                            rows = (
                                (spec.language,) + row
                                for row in _iter_page_rows(expanded, self.chunk_bytes)
                            )
                            count = _insert_batches(
                                connection,
                                "INSERT INTO raw_pages VALUES (?,?,?,?,?)",
                                rows,
                                progress=require_runtime_budget,
                            )
                        elif spec.table == "page_props":
                            rows = (
                                (spec.language,) + row
                                for row in _iter_prop_rows(expanded, self.chunk_bytes)
                            )
                            count = _insert_batches(
                                connection,
                                "INSERT INTO raw_props VALUES (?,?,?,?,?)",
                                rows,
                                progress=require_runtime_budget,
                            )
                        else:
                            rows = (
                                (spec.language,) + row
                                for row in _iter_redirect_rows(expanded, self.chunk_bytes)
                            )
                            count = _insert_batches(
                                connection,
                                "INSERT INTO raw_redirects VALUES (?,?,?,?,?,?)",
                                rows,
                                progress=require_runtime_budget,
                            )
                        # Force gzip trailer validation and drain the compressed stream.
                        if expanded.read(1) != b"":
                            raise CurrentRefreshError("gzip_trailing_data", "parser failed to consume the SQL stream")
                    while reader.read(self.chunk_bytes):
                        pass
                finally:
                    os.close(descriptor)
                if count <= 0:
                    raise CurrentRefreshError("empty_sql_table", "%s/%s contained no selected rows" % (spec.language, spec.table))
                if (
                    reader.total != spec.expected_bytes
                    or reader.sha256.hexdigest() != digest
                    or (spec.expected_sha1 is not None and reader.sha1.hexdigest() != spec.expected_sha1)
                ):
                    raise CurrentRefreshError("import_source_integrity_failed", "import stream differs from its acquisition receipt")
                connection.execute("COMMIT")
                require_runtime_budget()
            _derive_snapshot(connection)
            _derive_aliases_and_edges(connection)
            _coverage(connection)
            require_runtime_budget()
            pair_counts: Dict[str, int] = {}
            for source in LANGUAGES:
                for target in LANGUAGES:
                    if source == target:
                        continue
                    count = connection.execute(
                        "SELECT COUNT(*) FROM topic_edges WHERE source_language=? AND target_language=?",
                        (source, target),
                    ).fetchone()[0]
                    pair_counts[source + ">" + target] = int(count)
            counts = {
                "canonical_pages": int(connection.execute("SELECT COUNT(*) FROM canonical_pages").fetchone()[0]),
                "wikipedia_redirect_aliases": int(connection.execute("SELECT COUNT(*) FROM redirect_aliases").fetchone()[0]),
                "directed_topic_edges": int(connection.execute("SELECT COUNT(*) FROM topic_edges").fetchone()[0]),
                "quarantine_rows": int(connection.execute("SELECT COUNT(*) FROM quarantine").fetchone()[0]),
            }
            artifact_manifest_digest = _sha256_json(bindings)
            dumpstatus_manifest_digest = (
                _sha256_json(dumpstatus_bindings) if dumpstatus_bindings else None
            )
            semantic_header = {
                "decision_id": DECISION_ID,
                "snapshot_date": SNAPSHOT_DATE,
                "synthetic_fixture": synthetic_fixture,
                "artifact_manifest_digest": artifact_manifest_digest,
                "dumpstatus_manifest_digest": dumpstatus_manifest_digest,
                "relation": RELATION,
                "qid_role": QID_ROLE,
                "missing_relation": MISSING_RELATION,
                "forbidden_inferences": list(FORBIDDEN_INFERENCES),
            }
            semantic_digest = _semantic_digest(connection, semantic_header)
            metadata = {
                "schema": SNAPSHOT_RECEIPT_SCHEMA,
                "semantic_digest": semantic_digest,
                "relation": RELATION,
                "qid_role": QID_ROLE,
            }
            connection.execute("BEGIN IMMEDIATE")
            for key, value in sorted(metadata.items()):
                connection.execute("INSERT INTO snapshot_metadata VALUES (?,?)", (key, str(value)))
            # Raw import staging is intentionally excluded from the sealed
            # query database.  All retained identity, coverage, quarantine,
            # alias, and lineage facts are in deterministic derived tables and
            # the immutable artifact bindings in the receipt.
            connection.execute("DROP TABLE raw_redirects")
            connection.execute("DROP TABLE raw_props")
            connection.execute("DROP TABLE raw_pages")
            connection.execute("COMMIT")
            schema_fingerprint = _schema_fingerprint(connection)
            if connection.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
                raise CurrentRefreshError("sqlite_integrity_failed", "staged SQLite integrity check failed")
            if connection.execute("PRAGMA foreign_key_check").fetchall():
                raise CurrentRefreshError("sqlite_integrity_failed", "staged SQLite foreign key check failed")
            connection.execute("VACUUM")
            require_runtime_budget(final=True)
        except Exception as exc:
            connection.close()
            if progress_failure:
                _strict_remove_stage(
                    stage_dir,
                    original=progress_failure[0],
                    expected_identity=stage_identity,
                )
                raise progress_failure[0] from exc
            _strict_remove_stage(
                stage_dir, original=exc, expected_identity=stage_identity
            )
            raise
        connection.close()
        os.chmod(str(database), 0o600)
        try:
            database_bytes, database_sha256 = _file_sha256(
                database,
                self.chunk_bytes,
                progress=lambda: require_runtime_budget(final=True),
            )
        except Exception as exc:
            _strict_remove_stage(
                stage_dir, original=exc, expected_identity=stage_identity
            )
            raise
        receipt: Dict[str, Any] = {
            "schema": SNAPSHOT_RECEIPT_SCHEMA,
            "snapshot_id": "urn:hapa:language:wikidict-current-snapshot:sha256:" + semantic_digest,
            "decision_id": DECISION_ID,
            "snapshot_date": SNAPSHOT_DATE,
            "synthetic_fixture": synthetic_fixture,
            "production_current_coverage_claimed": False,
            "artifact_record_count": MANIFEST_RECORDS,
            "artifact_manifest_digest": artifact_manifest_digest,
            "artifact_bindings": bindings,
            "dumpstatus_record_count": len(dumpstatus_bindings),
            "dumpstatus_manifest_digest": dumpstatus_manifest_digest,
            "dumpstatus_bindings": dumpstatus_bindings,
            "semantic_digest": semantic_digest,
            "database_bytes": database_bytes,
            "database_sha256": database_sha256,
            "sqlite_application_id": SQLITE_APPLICATION_ID,
            "sqlite_user_version": SQLITE_USER_VERSION,
            "schema_fingerprint": schema_fingerprint,
            "truth_state": "current_staged",
            "queryable": True,
            "activation_performed": False,
            "backup_verified": False,
            "restore_verified": False,
            "relation": RELATION,
            "qid_role": QID_ROLE,
            "missing_relation": MISSING_RELATION,
            "forbidden_inferences": list(FORBIDDEN_INFERENCES),
            "license_provenance": {
                "source_terms_url": None
                if synthetic_fixture
                else "https://foundation.wikimedia.org/wiki/Policy:Terms_of_Use",
                "current_snapshot_relabelled_cc0": False,
                "redistribution_requires_separate_rights_gate": not synthetic_fixture,
                "synthetic_fixture": synthetic_fixture,
            },
            "counts": counts,
            "directed_pair_counts": pair_counts,
            "measured_vi_ko": {"vi>ko": pair_counts["vi>ko"], "ko>vi": pair_counts["ko>vi"]},
            "claim_limit": (
                "synthetic_parser_and_custody_proof_only_not_live_coverage_lexical_truth_or_pedagogy"
                if synthetic_fixture
                else "staged_topic_alignment_only_not_backup_restore_activation_lexical_gap_or_learning_card"
            ),
        }
        receipt["receipt_digest"] = _receipt_digest(receipt)
        try:
            _write_json_exclusive(stage_dir / "receipt.json", receipt)
            final_parent = _private_directory(
                self.snapshots / semantic_digest[:2]
            )
        except BaseException as original:
            _strict_remove_stage(
                stage_dir,
                original=original,
                expected_identity=stage_identity,
            )
            raise
        final = final_parent / semantic_digest
        if os.path.lexists(str(final)):
            final_details = final.lstat()
            if not stat.S_ISDIR(final_details.st_mode) or final.is_symlink():
                _strict_remove_stage(
                    stage_dir, expected_identity=stage_identity
                )
                raise CurrentRefreshError(
                    "snapshot_conflict", "existing snapshot path is not a real directory"
                )
            try:
                with CurrentSnapshotQuery(final) as query:
                    existing = dict(query.receipt)
            except Exception as exc:
                _strict_remove_stage(
                    stage_dir, expected_identity=stage_identity
                )
                raise CurrentRefreshError(
                    "snapshot_conflict", "existing immutable snapshot does not verify"
                ) from exc
            if existing.get("semantic_digest") != semantic_digest:
                _strict_remove_stage(
                    stage_dir, expected_identity=stage_identity
                )
                raise CurrentRefreshError("snapshot_conflict", "existing snapshot address drifted")
            _strict_remove_stage(stage_dir, expected_identity=stage_identity)
            if capacity_close is not None:
                capacity_close()
            return existing
        published = False
        try:
            require_runtime_budget(final=True)
            if final.exists() or final.is_symlink():
                raise CurrentRefreshError(
                    "snapshot_conflict",
                    "snapshot path appeared before publication",
                )
            os.replace(str(stage_dir), str(final))
            published = True
            _require_path_identity(
                final,
                stage_identity,
                kind="directory",
                code="snapshot_publication_identity_drift",
            )
            os.chmod(str(final), 0o700)
            require_runtime_budget(final=True, managed_root=final)
            if capacity_close is not None:
                capacity_close()
        except BaseException as original:
            if published:
                _rollback_file_publication(
                    final,
                    stage_dir,
                    original,
                    expected_identity=stage_identity,
                )
            _strict_remove_stage(
                stage_dir,
                original=original,
                expected_identity=stage_identity,
            )
            raise
        return receipt

    def build_current(self) -> Dict[str, Any]:
        """Build only when all six dumpstatus and all 18 production objects verify."""

        report = capacity_preflight(self.vault.state_root, self.decision_path)
        if not report["ok"]:
            raise CurrentRefreshError(
                "capacity_blocked", "current host is below one or more locked production build gates"
            )
        acquirer = CurrentDumpAcquirer(
            self.vault.state_root,
            decision_path=self.decision_path,
            chunk_bytes=self.chunk_bytes,
        )
        dumpstatus_receipts: List[Mapping[str, Any]] = []
        for language in LANGUAGES:
            receipt = acquirer.vault.verified_receipt(acquirer.dumpstatus_specs[language])
            if receipt is None:
                raise CurrentRefreshError("dumpstatus_closure_incomplete", "all six exact dumpstatus records must verify")
            acquirer._validate_dumpstatus(language, receipt)
            dumpstatus_receipts.append(receipt)
        receipts: List[Mapping[str, Any]] = []
        for language in LANGUAGES:
            for table in TABLES:
                receipt = acquirer.vault.verified_receipt(acquirer.artifact_specs[(language, table)])
                if receipt is None:
                    raise CurrentRefreshError("artifact_closure_incomplete", "all 18 production artifacts must verify")
                receipts.append(receipt)
        return self.build(
            receipts,
            synthetic_fixture=False,
            dumpstatus_receipts=dumpstatus_receipts,
        )


class CurrentSnapshotQuery:
    """Read-only, network-free access to one immutable staged snapshot."""

    def __init__(self, snapshot_directory: Union[str, Path]) -> None:
        self.root = Path(snapshot_directory)
        if self.root.is_symlink() or not self.root.is_dir():
            raise CurrentRefreshError("snapshot_unsafe", "snapshot root must be a real directory")
        self.receipt = _read_json(
            self.root / "receipt.json", recover_publication_alias=True
        )
        _validate_snapshot_receipt_contract(self.receipt)
        database = self.root / "graph.sqlite3"
        observed_bytes, observed_digest = _file_sha256(database)
        if observed_bytes != self.receipt.get("database_bytes") or observed_digest != self.receipt.get("database_sha256"):
            raise CurrentRefreshError("snapshot_database_invalid", "snapshot database differs from its immutable receipt")
        uri = database.resolve().as_uri() + "?mode=ro&immutable=1"
        self._connection = sqlite3.connect(uri, uri=True)
        self._connection.row_factory = sqlite3.Row
        self._connection.execute("PRAGMA query_only=ON")
        if int(self._connection.execute("PRAGMA application_id").fetchone()[0]) != SQLITE_APPLICATION_ID:
            self._connection.close()
            raise CurrentRefreshError("snapshot_schema_invalid", "snapshot application ID is invalid")
        if int(self._connection.execute("PRAGMA user_version").fetchone()[0]) != SQLITE_USER_VERSION:
            self._connection.close()
            raise CurrentRefreshError("snapshot_schema_invalid", "snapshot schema version is invalid")
        if _schema_fingerprint(self._connection) != self.receipt.get("schema_fingerprint"):
            self._connection.close()
            raise CurrentRefreshError("snapshot_schema_invalid", "snapshot schema fingerprint drifted")
        if self._connection.execute("PRAGMA quick_check").fetchone()[0] != "ok":
            self._connection.close()
            raise CurrentRefreshError("snapshot_database_invalid", "snapshot SQLite quick check failed")
        try:
            _verify_snapshot_semantics(self._connection, self.receipt, self.root)
        except Exception:
            self._connection.close()
            raise
        allowed_actions = {
            sqlite3.SQLITE_SELECT,
            sqlite3.SQLITE_READ,
        }

        def read_only_authorizer(
            action: int,
            _argument_one: Optional[str],
            _argument_two: Optional[str],
            _database: Optional[str],
            _trigger: Optional[str],
        ) -> int:
            return sqlite3.SQLITE_OK if action in allowed_actions else sqlite3.SQLITE_DENY

        self._connection.set_authorizer(read_only_authorizer)

    def close(self) -> None:
        self._connection.close()

    def __enter__(self) -> "CurrentSnapshotQuery":
        return self

    def __exit__(self, *_args: Any) -> None:
        self.close()

    @staticmethod
    def _language(value: str) -> str:
        if value not in LANGUAGES:
            raise CurrentRefreshError("language_invalid", "query language is outside the closure")
        return value

    def alignments(
        self,
        source_language: str,
        target_language: str,
        *,
        qid: Optional[str] = None,
        limit: int = 100,
    ) -> List[Dict[str, Any]]:
        source = self._language(source_language)
        target = self._language(target_language)
        if source == target:
            raise CurrentRefreshError("language_pair_invalid", "alignment requires two different languages")
        if isinstance(limit, bool) or not isinstance(limit, int) or limit <= 0 or limit > 1000:
            raise CurrentRefreshError("query_limit_invalid", "query limit must be between 1 and 1000")
        values: List[Any] = [source, target]
        statement = (
            "SELECT qid,source_title,target_title,relation FROM topic_edges "
            "WHERE source_language=? AND target_language=?"
        )
        if qid is not None:
            try:
                raw_qid = qid.encode("ascii", "strict")
            except (AttributeError, UnicodeEncodeError) as exc:
                raise CurrentRefreshError("qid_invalid", "query QID is malformed") from exc
            if QID_RE.fullmatch(raw_qid) is None:
                raise CurrentRefreshError("qid_invalid", "query QID is malformed")
            statement += " AND qid=?"
            values.append(qid)
        statement += " ORDER BY qid LIMIT ?"
        values.append(limit)
        return [
            {
                "qid": row["qid"],
                "source_language": source,
                "target_language": target,
                "source_title_bytes": bytes(row["source_title"]),
                "target_title_bytes": bytes(row["target_title"]),
                "relation": row["relation"],
                "qid_role": QID_ROLE,
                "lexical_equivalence_claimed": False,
            }
            for row in self._connection.execute(statement, tuple(values))
        ]

    def aliases(self, language: str, qid: str) -> List[Dict[str, Any]]:
        selected = self._language(language)
        try:
            raw_qid = qid.encode("ascii", "strict")
        except (AttributeError, UnicodeEncodeError) as exc:
            raise CurrentRefreshError("qid_invalid", "query QID is malformed") from exc
        if QID_RE.fullmatch(raw_qid) is None:
            raise CurrentRefreshError("qid_invalid", "query QID is malformed")
        return [
            {
                "language": selected,
                "qid": row["qid"],
                "alias_page_id": int(row["alias_page_id"]),
                "alias_title_bytes": bytes(row["alias_title"]),
                "target_namespace": int(row["target_namespace"]),
                "target_title_bytes": bytes(row["target_title"]),
                "resolved_canonical_title_bytes": bytes(row["resolved_canonical_title"]),
                "redirect_hops": int(row["redirect_hops"]),
                "fragment_bytes": bytes(row["fragment"]),
                "alias_kind": row["alias_kind"],
            }
            for row in self._connection.execute(
                "SELECT * FROM redirect_aliases WHERE language=? AND qid=? ORDER BY alias_page_id",
                (selected, qid),
            )
        ]


def snapshot_directory(state_root: Union[str, Path], semantic_digest: str) -> Path:
    """Derive an immutable snapshot path from its semantic content address."""

    if HEX64_RE.fullmatch(semantic_digest) is None:
        raise CurrentRefreshError("digest_invalid", "snapshot semantic digest is invalid")
    root = _canonical_state_root(state_root, create=False)
    return root / "wikidict-current-refresh" / "snapshots" / "sha256" / semantic_digest[:2] / semantic_digest
