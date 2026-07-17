"""Bounded local service facade for the Hapa Language data foundation.

The facade deliberately accepts identifiers and closed commands, never URLs,
raw uploads, or caller-selected filesystem paths.  It coordinates the corpus,
opportunity science, private triage ledger, candidate-only Card forge, and the
full-data backup manager without weakening any of their truth boundaries.
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import stat
import tempfile
import threading
import unicodedata
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

from .card_forge import (
    CardForgeError,
    forge_card_candidate,
    inspect_card_opportunity,
    validate_card_opportunity_marker,
)
from .corpus import CorpusError, CorpusStore
from .current_refresh_projection import (
    CurrentRefreshProjectionError,
    project_current_refresh,
)
from .evidence_catalog import validate_evidence_source_catalog
from .events import canonical_json
from .full_data_backup import (
    ABSOLUTE_MAX_LOGICAL_BYTES,
    DEFAULT_MAX_LOGICAL_BYTES,
    DEFAULT_RESERVE_BYTES,
    FullDataBackupError,
    FullDataBackupManager,
)
from .gap_discovery import GapDiscoveryEngine, GapDiscoveryError
from .opportunity_evaluation import (
    OpportunityEvaluationError,
    rank_opportunities,
    score_opportunity,
    triage_ranking,
    validate_value_score,
    value_policy,
)
from .opportunity_evidence import (
    OpportunityEvidenceError,
    OpportunityEvidenceIndex,
    build_production_readiness_report,
)
from .opportunity_registry import (
    ACTION_SCHEMA,
    ACTION_TRIAGE_STATUS,
    OpportunityDecisionRegistry,
    OpportunityRegistryError,
    stable_action_id,
    validate_triage_action,
)
from .wikidict_catalog import (
    project_wikidict_coverage,
    validate_wikidict_source_catalog,
)
from .wikidict_current_refresh import CurrentRefreshError, capacity_preflight
from .capacity_reservations import (
    CapacityReservationCoordinator,
    CapacityReservationError,
    capacity_control_root,
)


STATUS_SCHEMA = "hapa.language.data-foundation-status.v1"
CATALOG_SCHEMA = "hapa.language.data-foundation-catalog.v1"
JOBS_SCHEMA = "hapa.language.data-foundation-job-list.v1"
SEARCH_SCHEMA = "hapa.language.lexicon-search-result.v1"
OPPORTUNITY_LIST_SCHEMA = "hapa.language.opportunity-list.v1"
OPPORTUNITY_DETAIL_SCHEMA = "hapa.language.opportunity-detail.v1"
DISCOVERY_SCHEMA = "hapa.language.opportunity-discovery-operation.v1"
RANK_SCHEMA = "hapa.language.opportunity-rank-operation.v1"
TRIAGE_PLAN_SCHEMA = "hapa.language.opportunity-triage-plan.v1"
MARK_SCHEMA = "hapa.language.opportunity-mark-operation.v1"
DRAFT_SCHEMA = "hapa.language.opportunity-draft-operation.v1"
BACKUP_PLAN_SCHEMA = "hapa.language.full-data-backup-plan.v1"
JOB_SCHEMA = "hapa.language.data-foundation-job.v1"

CORE_LANGUAGES = ("en", "it", "ja", "zh", "vi", "ko")
CARD_FORGE_OPPORTUNITY_FIELDS = (
    "schema_version",
    "opportunity_id",
    "source_language",
    "source_lexical_sense_id",
    "target_language",
    "target_realization",
    "truth_status",
    "snapshot_ids",
    "signal_ids",
    "lexical_evidence_ids",
    "usage_evidence_ids",
    "counterevidence_ids",
    "evidence_obligations",
    "review_status",
    "candidate_only",
    "accepted_for_teaching",
    "publication_status",
    "extensions",
)
MAX_LIST_LIMIT = 100
MAX_SEARCH_LIMIT = 100
MAX_RANK_ITEMS = 500
MAX_JOB_LIMIT = 100
SAFE_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$")
LANGUAGE = re.compile(r"^[a-z]{2,3}(?:-[A-Za-z0-9]{2,8})*$")


class DataFoundationError(RuntimeError):
    """Stable, adapter-safe error for this facade."""

    def __init__(self, code: str, message: str, status: int = 400) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.status = status


def _digest(value: Any) -> str:
    return hashlib.sha256(canonical_json(value).encode("utf-8")).hexdigest()


def _read_json(path: Path) -> Dict[str, Any]:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, ValueError, json.JSONDecodeError) as exc:
        raise DataFoundationError(
            "data_foundation_resource_unavailable",
            "required local data-foundation metadata is unavailable",
            503,
        ) from exc
    if not isinstance(value, dict):
        raise DataFoundationError(
            "data_foundation_resource_invalid",
            "required local data-foundation metadata is invalid",
            503,
        )
    return value


def _bounded_int(
    value: Any,
    field: str,
    *,
    minimum: int = 1,
    maximum: int = 100,
) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not minimum <= value <= maximum:
        raise DataFoundationError(
            "invalid_%s" % field,
            "%s must be an integer between %d and %d" % (field, minimum, maximum),
        )
    return value


def _text(value: Any, field: str, *, maximum: int = 1024) -> str:
    if not isinstance(value, str) or not value or len(value) > maximum:
        raise DataFoundationError(
            "invalid_%s" % field,
            "%s must be a non-empty bounded string" % field,
        )
    return value


def _safe_id(value: Any, field: str) -> str:
    result = _text(value, field, maximum=128)
    if SAFE_ID.fullmatch(result) is None:
        raise DataFoundationError(
            "invalid_%s" % field,
            "%s must use only safe identifier characters" % field,
        )
    return result


def _language(value: Any, field: str) -> str:
    result = _text(value, field, maximum=32)
    if LANGUAGE.fullmatch(result) is None:
        raise DataFoundationError("invalid_%s" % field, "%s is invalid" % field)
    return result


def _closed(command: Mapping[str, Any], allowed: Sequence[str], label: str) -> Dict[str, Any]:
    if not isinstance(command, Mapping):
        raise DataFoundationError("invalid_%s" % label, "%s must be an object" % label)
    unknown = sorted(set(command) - set(allowed))
    if unknown:
        raise DataFoundationError(
            "invalid_%s" % label,
            "%s contains unsupported fields" % label,
        )
    return dict(command)


def _encode_cursor(query: Mapping[str, Any], after: Sequence[Any]) -> str:
    basis = {"query_sha256": _digest(query), "after": list(after)}
    envelope = {"basis": basis, "sha256": _digest(basis)}
    return base64.urlsafe_b64encode(canonical_json(envelope).encode("utf-8")).decode("ascii").rstrip("=")


def _decode_cursor(value: Optional[str], query: Mapping[str, Any], width: int) -> Optional[List[Any]]:
    if value is None:
        return None
    if not isinstance(value, str) or not value or len(value) > 4096:
        raise DataFoundationError("invalid_cursor", "cursor is invalid")
    try:
        raw = base64.urlsafe_b64decode(value + "=" * (-len(value) % 4))
        envelope = json.loads(raw.decode("utf-8"))
    except (ValueError, UnicodeError, json.JSONDecodeError) as exc:
        raise DataFoundationError("invalid_cursor", "cursor is malformed") from exc
    if (
        not isinstance(envelope, Mapping)
        or not isinstance(envelope.get("basis"), Mapping)
        or envelope.get("sha256") != _digest(envelope["basis"])
        or envelope["basis"].get("query_sha256") != _digest(query)
        or not isinstance(envelope["basis"].get("after"), list)
        or len(envelope["basis"]["after"]) != width
    ):
        raise DataFoundationError("invalid_cursor", "cursor does not bind this query")
    return list(envelope["basis"]["after"])


def _json_list(value: Any) -> List[Any]:
    result = json.loads(value)
    return result if isinstance(result, list) else []


def _json_object(value: Any) -> Dict[str, Any]:
    result = json.loads(value)
    return result if isinstance(result, dict) else {}


class DataFoundationService:
    """Coordinate bounded data-foundation operations for one application state."""

    def __init__(self, application: Any) -> None:
        self.application = application
        self.state_root: Path = application.state_root
        self.data_root: Path = application.data_root
        self.corpus: CorpusStore = application.corpus_store
        self.storage = application.storage
        self.registry = OpportunityDecisionRegistry(self.storage, self.corpus)
        self._foundation_root = self.state_root / "data-foundation"
        self._jobs_root = self._foundation_root / "jobs"
        self._backup_root = self.state_root.parent / (self.state_root.name + "-full-data-backups")
        self._lock = threading.RLock()

    @property
    def _wikidict_catalog_path(self) -> Path:
        return self.data_root / "wikidict" / "source-catalog.json"

    @property
    def _evidence_catalog_path(self) -> Path:
        return self.data_root / "evidence" / "source-catalog.json"

    def _catalogs(self) -> Tuple[Dict[str, Any], Dict[str, Any]]:
        try:
            wiki = validate_wikidict_source_catalog(_read_json(self._wikidict_catalog_path))
            evidence = validate_evidence_source_catalog(_read_json(self._evidence_catalog_path))
        except DataFoundationError:
            raise
        except Exception as exc:
            raise DataFoundationError(
                "data_foundation_catalog_invalid",
                "local source catalogs do not validate",
                503,
            ) from exc
        return wiki, evidence

    def _counts(self) -> Dict[str, int]:
        connection = self.corpus.connect()
        try:
            return {
                name: int(connection.execute("SELECT COUNT(*) FROM %s" % table).fetchone()[0])
                for name, table in (
                    ("datasets", "datasets"),
                    ("dataset_files", "dataset_files"),
                    ("physical_rows", "source_rows"),
                    ("titles", "titles"),
                    ("directed_edges", "directed_edges"),
                    ("opportunities", "opportunities"),
                    ("scores", "opportunity_scores"),
                    ("triage_decisions", "opportunity_triage_inputs"),
                )
            }
        finally:
            connection.close()

    def _language_custody(self) -> List[Dict[str, Any]]:
        labels = {
            "en": "English",
            "it": "Italiano",
            "ja": "日本語",
            "zh": "中文",
            "vi": "Tiếng Việt",
            "ko": "한국어",
        }
        connection = self.corpus.connect()
        try:
            rows = connection.execute(
                """
                SELECT CASE WHEN row_format='pair_tsv' THEN target_language
                            ELSE source_language END AS owner_language,
                       SUM(row_count) AS physical_rows,
                       MIN(snapshot_id) AS snapshot_id,
                       MIN(source_revision) AS source_revision,
                       MIN(license_identifier) AS license_identifier,
                       COUNT(DISTINCT snapshot_id) AS snapshot_count,
                       COUNT(DISTINCT source_revision) AS revision_count,
                       COUNT(DISTINCT license_identifier) AS license_count
                FROM file_imports
                GROUP BY owner_language
                """
            ).fetchall()
        finally:
            connection.close()
        by_language = {str(row[0]): row for row in rows if row[0] is not None}
        result: List[Dict[str, Any]] = []
        for language in CORE_LANGUAGES:
            row = by_language.get(language)
            local = row is not None and int(row[1]) > 0
            result.append(
                {
                    "language": language,
                    "label": labels[language],
                    "snapshot_state": "historical" if local else "missing",
                    "snapshot_id": (
                        str(row[2])
                        if local and int(row[5]) == 1
                        else ("multiple_pinned_snapshots" if local else None)
                    ),
                    "revision": (
                        str(row[3])
                        if local and int(row[6]) == 1
                        else ("multiple_pinned_revisions" if local else None)
                    ),
                    "license": (
                        str(row[4])
                        if local and int(row[7]) == 1
                        else ("multiple_declared_licenses" if local else None)
                    ),
                    "local": local,
                    "verified": local,
                    "current": False,
                    "historical": local,
                    "stale": local,
                    "physical_rows": int(row[1]) if local else 0,
                    "eligible_rows": 0,
                    "quarantined_rows": None,
                }
            )
        return result

    def _current_capacity(self) -> Dict[str, Any]:
        try:
            report = capacity_preflight(self.state_root)
        except (CurrentRefreshError, OSError) as exc:
            raise DataFoundationError(
                "capacity_unavailable", "current-refresh capacity is unavailable", 503
            ) from exc
        required = int(report["derived_start_gate_bytes"])
        immediately_free = int(report["immediately_free_bytes"])
        available_for_start = int(report["available_for_start_gate_bytes"])
        result: Dict[str, Any] = {
            "status": report["result"],
            "queryable": False,
            "network_used": False,
            "required_free_bytes": required,
            "observed_free_bytes": immediately_free,
            "volume_total_bytes": report["volume_total_bytes"],
            "immediately_free_bytes": immediately_free,
            "important_usage_available_bytes": report[
                "important_usage_available_bytes"
            ],
            "important_usage_measurement": report["important_usage_measurement"],
            "estimated_reclaimable_bytes": report["estimated_reclaimable_bytes"],
            "build_peak_bytes": report["build_peak_bytes"],
            "untouched_reserve_bytes": report["untouched_reserve_bytes"],
            "available_for_start_gate_bytes": available_for_start,
            "capacity_basis": report["capacity_basis"],
            "shortfall_bytes": max(0, required - available_for_start),
            "measured_at": report["measured_at"],
            "expires_at": report["expires_at"],
            "capacity_receipt_sha256": report["receipt_digest"],
            "capacity_receipt_state": report["receipt_freshness"],
            "truth_status": "partial",
            "measurement_scope": "live_expiring_current_state_root_device",
            "claim_limit": "capacity_permission_only_not_snapshot_or_query_proof",
        }
        receipt_root = self.state_root / "receipts" / "current"
        if receipt_root.exists() and not receipt_root.is_symlink() and receipt_root.is_dir():
            receipts = sorted(receipt_root.glob("current-snapshot-debt-*.json"))
            if receipts:
                debt = _read_json(receipts[-1])
                if debt.get("schema") == "hapa.language.wikidict-current-debt.v1":
                    result["latest_debt_receipt_sha256"] = debt.get("debt_sha256")
        return result

    def _backup_status(self, backup_ids: Sequence[str]) -> Dict[str, Any]:
        if not backup_ids:
            return {
                "status": "not_present",
                "verified": False,
                "storage_truth": "unavailable",
                "backup_id": None,
            }
        selected = backup_ids[-1]
        manifest_path = self._backup_root / selected / "manifest.json"
        storage_truth = "unavailable"
        if manifest_path.is_file() and not manifest_path.is_symlink():
            manifest = _read_json(manifest_path)
            storage = manifest.get("storage")
            if isinstance(storage, Mapping) and isinstance(storage.get("truth"), str):
                storage_truth = str(storage["truth"])
        return {
            "status": "present_verification_required",
            "verified": False,
            "storage_truth": storage_truth,
            "backup_id": selected,
        }

    def status(self) -> Dict[str, Any]:
        wiki, evidence = self._catalogs()
        coverage = project_wikidict_coverage(wiki)
        counts = self._counts()
        evidence_sources = evidence.get("sources", [])
        acquired = [
            item for item in evidence_sources
            if isinstance(item, Mapping) and item.get("acquisition_status") == "acquired_verified"
        ]
        discovery_readiness = build_production_readiness_report(evidence)
        jobs = self.jobs(limit=MAX_JOB_LIMIT)
        backups = self._backup_ids()
        current = self._current_capacity()
        languages = self._language_custody()
        available_directions = int(coverage["available_direction_count"])
        resource_gap_directions = int(coverage["unavailable_direction_count"])
        production_resource_gaps = sum(
            item.get("status") == "resource_gap"
            for item in discovery_readiness["directions"]
        )
        backup_status = self._backup_status(backups)
        hybrid_projection = self.hybrid_projection_status()
        try:
            capacity_reservations = CapacityReservationCoordinator(
                capacity_control_root()
            ).status(self.state_root)
        except CapacityReservationError as exc:
            raise DataFoundationError(
                exc.code, "capacity reservation status is unavailable", 503
            ) from exc
        truth_status = (
            "historical_partial" if counts["physical_rows"] else "resource_debt"
        )
        result = {
            "ok": True,
            "schema_version": STATUS_SCHEMA,
            "truth_status": truth_status,
            "languages": list(CORE_LANGUAGES),
            "language_custody": languages,
            "directed_pair_count": 30,
            "corpus": {
                **counts,
                "physical_rows": counts["physical_rows"],
                "query_state": (
                    "historical_qa_gated" if counts["physical_rows"] else "not_imported"
                ),
                "historical_snapshot_status": "local_verified" if counts["datasets"] else "not_imported",
                "current_snapshot": current,
                "network_required_for_reads": False,
            },
            "coverage": {
                "direction_count": int(coverage["ordered_direction_count"]),
                "available_directions": available_directions,
                "resource_gap_directions": resource_gap_directions,
                "basis": "pinned_historical_catalog_not_lexical_equivalence",
            },
            "disk": {
                "free_bytes": current["immediately_free_bytes"],
                "volume_total_bytes": current["volume_total_bytes"],
                "immediately_free_bytes": current["immediately_free_bytes"],
                "important_usage_available_bytes": current[
                    "important_usage_available_bytes"
                ],
                "important_usage_measurement_status": current[
                    "important_usage_measurement"
                ]["status"],
                "estimated_reclaimable_bytes": current[
                    "estimated_reclaimable_bytes"
                ],
                "build_peak_bytes": current["build_peak_bytes"],
                "untouched_reserve_bytes": current["untouched_reserve_bytes"],
                "available_for_start_gate_bytes": current[
                    "available_for_start_gate_bytes"
                ],
                "required_current_bytes": current["required_free_bytes"],
                "capacity_status": current["status"],
                "capacity_basis": current["capacity_basis"],
                "shortfall_bytes": current["shortfall_bytes"],
                "measured_at": current["measured_at"],
                "expires_at": current["expires_at"],
                "capacity_receipt_sha256": current["capacity_receipt_sha256"],
                "capacity_receipt_state": current["capacity_receipt_state"],
                "capacity_reservations": capacity_reservations,
            },
            "backup": backup_status,
            "catalogs": {
                "wikidict": {
                    "catalog_id": wiki.get("catalog_id"),
                    "status": "validated_historical",
                    "coverage": coverage,
                },
                "independent_evidence": {
                    "status": discovery_readiness["status"],
                    "source_count": len(evidence_sources),
                    "acquired_verified_count": len(acquired),
                    "ready_direction_count": sum(
                        item.get("status") != "resource_gap"
                        for item in discovery_readiness["directions"]
                    ),
                    "resource_gap_direction_count": sum(
                        item.get("status") == "resource_gap"
                        for item in discovery_readiness["directions"]
                    ),
                },
            },
            "opportunity_science": {
                "status": discovery_readiness["status"],
                "production_status": discovery_readiness["status"],
                "candidate_count": counts["opportunities"],
                "resource_gap_count": production_resource_gaps,
                "calibration_status": "pair_uncalibrated",
                "uncalibrated_opportunities": counts["opportunities"],
                "fixture_promotion_allowed": False,
                "accepted_for_teaching": False,
            },
            "hybrid_projection": hybrid_projection,
            "jobs": jobs["items"][:5],
            "job_summary": {"count": jobs["count"], "latest": jobs["items"][:5]},
            "full_data_backups": {
                "count": len(backups),
                "ids": backups[:20],
                "device_loss_protection_inferred": False,
            },
            "candidate_only": True,
            "accepted_for_teaching": False,
        }
        result["status_sha256"] = _digest(result)
        return result

    def hybrid_projection_status(self) -> Dict[str, Any]:
        """Project append-only hybrid receipts without sockets or state writes."""

        from .elasticsearch_runtime import (
            ElasticsearchRuntimeError,
            project_hybrid_runtime_status,
        )

        try:
            return project_hybrid_runtime_status(self.state_root)
        except ElasticsearchRuntimeError as exc:
            raise DataFoundationError(
                exc.code,
                "hybrid projection status could not be verified",
                503,
            ) from exc

    def current_refresh_status(self) -> Dict[str, Any]:
        """Inspect current-refresh custody without measuring or mutating state."""

        return project_current_refresh(self.state_root)

    def source_locks_status(self) -> Dict[str, Any]:
        """Inspect committed source-lock metadata without network or state writes."""

        from .source_locks import SourceLockError, source_lock_status

        try:
            return source_lock_status(data_root=self.data_root)
        except SourceLockError as exc:
            raise DataFoundationError(
                exc.code, "source-lock status could not be verified", 503
            ) from exc

    def catalog(self) -> Dict[str, Any]:
        wiki, evidence = self._catalogs()
        readiness = build_production_readiness_report(evidence)
        repositories = []
        for item in wiki.get("repositories", []):
            repositories.append(
                {
                    "repository_id": item.get("repository_id"),
                    "target_language": item.get("target_language"),
                    "role": item.get("role"),
                    "commit_oid": item.get("commit_oid"),
                    "tree_oid": item.get("tree_oid"),
                    "freshness_status": item.get("freshness_status"),
                    "license_evidence_status": (
                        item.get("license", {}).get("evidence_status")
                        if isinstance(item.get("license"), Mapping)
                        else None
                    ),
                }
            )
        sources = []
        for item in evidence.get("sources", []):
            sources.append(
                {
                    "source_id": item.get("source_id"),
                    "name": item.get("name"),
                    "roles": list(item.get("roles", [])),
                    "languages": list(item.get("languages", [])),
                    "acquisition_status": item.get("acquisition_status"),
                    "selected_for_promotion": item.get("selected_for_promotion") is True,
                    "version_status": (
                        item.get("version", {}).get("status")
                        if isinstance(item.get("version"), Mapping)
                        else None
                    ),
                    "digest_status": (
                        item.get("digest", {}).get("status")
                        if isinstance(item.get("digest"), Mapping)
                        else None
                    ),
                }
            )
        result = {
            "ok": True,
            "schema_version": CATALOG_SCHEMA,
            "wikidict": {
                "catalog_id": wiki.get("catalog_id"),
                "version": wiki.get("version"),
                "truth_boundary": wiki.get("generated_from", {}).get("truth_boundary"),
                "repositories": repositories,
                "coverage": project_wikidict_coverage(wiki),
            },
            "independent_evidence": {
                "catalog_id": evidence.get("catalog_id"),
                "version": evidence.get("version"),
                "sources": sources,
                "production_promotion_ready": readiness["status"] != "resource_gap",
                "production_status": readiness["status"],
                "resource_gap_direction_count": sum(
                    item.get("status") == "resource_gap"
                    for item in readiness["directions"]
                ),
            },
            "network_used": False,
            "caller_selected_resource": False,
        }
        result["catalog_sha256"] = _digest(result)
        return result

    def _job_path(self, operation: str, key: str) -> Path:
        return self._jobs_root / (operation + "-" + hashlib.sha256(key.encode("utf-8")).hexdigest() + ".json")

    @staticmethod
    def _real_directory(path: Path, *, create: bool = False) -> bool:
        try:
            details = path.lstat()
        except FileNotFoundError:
            if not create:
                return False
            try:
                os.mkdir(str(path), 0o700)
                details = path.lstat()
            except OSError as exc:
                raise DataFoundationError(
                    "storage_unavailable", "data-foundation storage is unavailable", 503
                ) from exc
        except OSError as exc:
            raise DataFoundationError(
                "storage_unavailable", "data-foundation storage is unavailable", 503
            ) from exc
        if stat.S_ISLNK(details.st_mode) or not stat.S_ISDIR(details.st_mode):
            raise DataFoundationError(
                "storage_unsafe", "data-foundation storage is unsafe", 503
            )
        if hasattr(os, "geteuid") and details.st_uid != os.geteuid():
            raise DataFoundationError(
                "storage_unsafe", "data-foundation storage is unsafe", 503
            )
        return True

    def _validate_job_roots(self, *, create: bool) -> bool:
        foundation_exists = self._real_directory(
            self._foundation_root, create=create
        )
        if not foundation_exists:
            return False
        return self._real_directory(self._jobs_root, create=create)

    def _read_job(self, path: Path) -> Dict[str, Any]:
        value = _read_json(path)
        if value.get("schema_version") != JOB_SCHEMA:
            raise DataFoundationError("data_foundation_job_invalid", "stored job is invalid", 500)
        supplied = value.get("job_sha256")
        basis = dict(value)
        basis.pop("job_sha256", None)
        if supplied != _digest(basis):
            raise DataFoundationError("data_foundation_job_invalid", "stored job does not verify", 500)
        return value

    def _existing_job(
        self, operation: str, key: str, command: Mapping[str, Any]
    ) -> Optional[Dict[str, Any]]:
        """Return an exact replay or reject a key conflict before side effects."""

        operation = _safe_id(operation, "operation")
        key = _safe_id(key, "idempotency_key")
        if not self._validate_job_roots(create=False):
            return None
        path = self._job_path(operation, key)
        if not path.exists():
            return None
        existing = self._read_job(path)
        if existing.get("command_sha256") != _digest(command):
            raise DataFoundationError(
                "idempotency_conflict",
                "idempotency key was already used for a different command",
                409,
            )
        return existing

    def _store_job(
        self,
        operation: str,
        key: str,
        command: Mapping[str, Any],
        result: Mapping[str, Any],
    ) -> Dict[str, Any]:
        operation = _safe_id(operation, "operation")
        key = _safe_id(key, "idempotency_key")
        command_sha = _digest(command)
        path = self._job_path(operation, key)
        with self._lock:
            self._validate_job_roots(create=True)
            if path.exists():
                existing = self._read_job(path)
                if existing.get("command_sha256") != command_sha:
                    raise DataFoundationError(
                        "idempotency_conflict",
                        "idempotency key was already used for a different command",
                        409,
                    )
                return existing
            basis = {
                "schema_version": JOB_SCHEMA,
                "job_id": "data-foundation-job:sha256:" + hashlib.sha256(
                    (operation + "\x00" + key).encode("utf-8")
                ).hexdigest(),
                "operation": operation,
                "status": "completed",
                "created_at": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
                "command_sha256": command_sha,
                "result_sha256": _digest(result),
                "result": dict(result),
                "privacy_class": "local_private" if operation in {"triage", "mark", "draft"} else "local",
                "export_class": "never" if operation in {"triage", "mark", "draft"} else "conditional",
            }
            value = {**basis, "job_sha256": _digest(basis)}
            encoded = (canonical_json(value) + "\n").encode("utf-8")
            try:
                descriptor = os.open(
                    str(path),
                    os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0),
                    0o600,
                )
                try:
                    os.write(descriptor, encoded)
                    os.fsync(descriptor)
                finally:
                    os.close(descriptor)
            except FileExistsError:
                existing = self._read_job(path)
                if existing.get("command_sha256") != command_sha:
                    raise DataFoundationError("idempotency_conflict", "idempotency key conflict", 409)
                return existing
            return value

    @staticmethod
    def _job_summary(value: Mapping[str, Any]) -> Dict[str, Any]:
        return {
            "job_id": value.get("job_id"),
            "operation": value.get("operation"),
            "status": value.get("status"),
            "created_at": value.get("created_at"),
            "result_sha256": value.get("result_sha256"),
            "privacy_class": value.get("privacy_class"),
            "export_class": value.get("export_class"),
        }

    def jobs(self, *, limit: int = 50) -> Dict[str, Any]:
        limit = _bounded_int(limit, "limit", maximum=MAX_JOB_LIMIT)
        items: List[Dict[str, Any]] = []
        if self._validate_job_roots(create=False):
            for path in sorted(self._jobs_root.glob("*.json")):
                if path.is_file() and not path.is_symlink():
                    items.append(self._job_summary(self._read_job(path)))
        items.sort(key=lambda item: (str(item.get("created_at", "")), str(item.get("job_id", ""))), reverse=True)
        return {
            "ok": True,
            "schema_version": JOBS_SCHEMA,
            "items": items[:limit],
            "count": min(len(items), limit),
            "total": len(items),
            "limit": limit,
            "bounded": True,
            "results_redacted": True,
        }

    def lexicon_search(
        self,
        *,
        query: str,
        language: str,
        target_language: Optional[str] = None,
        match: str = "prefix",
        limit: int = 25,
        cursor: Optional[str] = None,
    ) -> Dict[str, Any]:
        query = _text(query, "query", maximum=512)
        language = _language(language, "language")
        target = None if target_language is None else _language(target_language, "target_language")
        if target == language:
            raise DataFoundationError("invalid_target_language", "target language must differ")
        if match not in {"exact", "prefix"}:
            raise DataFoundationError("invalid_match", "match must be exact or prefix")
        limit = _bounded_int(limit, "limit", maximum=MAX_SEARCH_LIMIT)
        search = unicodedata.normalize("NFC", query.casefold())
        query_basis = {
            "query": query,
            "language": language,
            "target_language": target,
            "match": match,
        }
        after = _decode_cursor(cursor, query_basis, 2)
        after_search = "" if after is None else _text(after[0], "cursor")
        after_id = "" if after is None else _text(after[1], "cursor")
        parameters: List[Any] = [language]
        where = ["a.language=?", "a.alias_kind='search'"]
        if match == "exact":
            where.append("a.search_text=?")
            parameters.append(search)
        else:
            where.extend(("a.search_text>=?", "a.search_text<?"))
            parameters.extend((search, search + "\U0010ffff"))
        where.append("(a.search_text>? OR (a.search_text=? AND t.title_id>?))")
        parameters.extend((after_search, after_search, after_id))
        target_join = ""
        if target is not None:
            target_join = (
                " AND EXISTS (SELECT 1 FROM directed_edges e "
                "WHERE e.source_title_id=t.title_id AND e.source_language=t.language "
                "AND e.target_language=? AND e.eligibility='eligible_namespace_zero')"
            )
            parameters.append(target)
        parameters.append(limit + 1)
        connection = self.corpus.connect()
        try:
            rows = list(
                connection.execute(
                    "SELECT a.search_text,t.title_id,t.language,t.display_text,t.display_sha256,"
                    "t.nfc_text,t.namespace FROM title_aliases a JOIN titles t ON t.title_id=a.title_id "
                    "WHERE " + " AND ".join(where) + target_join
                    + " ORDER BY a.search_text,t.title_id LIMIT ?",
                    tuple(parameters),
                )
            )
            items: List[Dict[str, Any]] = []
            for row in rows[:limit]:
                state_rows = list(
                    connection.execute(
                        "SELECT DISTINCT d.snapshot_id,d.acquisition_status,o.eligibility,o.truth_status "
                        "FROM title_observations o JOIN datasets d ON d.dataset_id=o.dataset_id "
                        "WHERE o.title_id=? ORDER BY d.snapshot_id,o.eligibility",
                        (row[1],),
                    )
                )
                acquisition = sorted({str(item[1]) for item in state_rows})
                eligibility = sorted({str(item[2]) for item in state_rows})
                items.append(
                    {
                        "title_id": row[1],
                        "language": row[2],
                        "display_text": row[3],
                        "display_sha256": row[4],
                        "nfc_text": row[5],
                        "namespace": int(row[6]),
                        "snapshot_ids": sorted({str(item[0]) for item in state_rows}),
                        "acquisition_states": acquisition,
                        "eligibility_states": eligibility,
                        "historical": True,
                        "current": False,
                        "partial": "partial" in acquisition,
                        "stale": True,
                        "quarantined": any(item.startswith("quarantined_") for item in eligibility),
                        "truth_boundary": "title_alignment_not_lexical_equivalence",
                    }
                )
        finally:
            connection.close()
        next_cursor = None
        if len(rows) > limit:
            last = rows[limit - 1]
            next_cursor = _encode_cursor(query_basis, [last[0], last[1]])
        return {
            "ok": True,
            "schema_version": SEARCH_SCHEMA,
            "query": query_basis,
            "items": items,
            "count": len(items),
            "limit": limit,
            "next_cursor": next_cursor,
            "bounded": True,
            "network_used": False,
            "accepted_for_teaching": False,
        }

    @staticmethod
    def _opportunity_from_row(row: Mapping[str, Any]) -> Dict[str, Any]:
        return {
            "schema_version": row["schema_version"],
            "opportunity_id": row["opportunity_id"],
            "source_language": row["source_language"],
            "target_language": row["target_language"],
            "source_lexical_sense_id": row["source_lexical_sense_id"],
            "target_realization": row["target_realization"],
            "snapshot_ids": _json_list(row["snapshot_ids_json"]),
            "signal_ids": _json_list(row["signal_ids_json"]),
            "lexical_evidence_ids": _json_list(row["lexical_evidence_ids_json"]),
            "usage_evidence_ids": _json_list(row["usage_evidence_ids_json"]),
            "counterevidence_ids": _json_list(row["counterevidence_ids_json"]),
            "evidence_obligations": _json_list(row["evidence_obligations_json"]),
            "method": row["method"],
            "method_version": row["method_version"],
            "truth_status": row["truth_status"],
            "review_status": row["review_status"],
            "evidence_sha256": row["evidence_sha256"],
            "lineage_sha256": row["lineage_sha256"],
            "candidate_only": True,
            "accepted_for_teaching": False,
            "publication_status": "not_published",
            "extensions": _json_object(row["extensions_json"]),
        }

    @staticmethod
    def _card_forge_opportunity(value: Mapping[str, Any]) -> Dict[str, Any]:
        return {field: value[field] for field in CARD_FORGE_OPPORTUNITY_FIELDS}

    def _opportunity_scores(self, connection: Any, opportunity_id: str) -> List[Dict[str, Any]]:
        rows = list(
            connection.execute(
                "SELECT policy_version,total_basis_points,uncertainty_basis_points,components_json,"
                "score_sha256,is_current,receipt_json FROM opportunity_scores WHERE opportunity_id=? "
                "ORDER BY is_current DESC,policy_version",
                (opportunity_id,),
            )
        )
        result: List[Dict[str, Any]] = []
        for row in rows:
            if row[6] is not None:
                try:
                    receipt = validate_value_score(json.loads(str(row[6])))
                except (OpportunityEvaluationError, ValueError, TypeError, json.JSONDecodeError) as exc:
                    raise DataFoundationError(
                        "opportunity_score_receipt_invalid",
                        "stored opportunity score receipt does not verify",
                        500,
                    ) from exc
                if (
                    receipt["opportunity_id"] != opportunity_id
                    or receipt["policy_version"] != row[0]
                    or receipt["total_basis_points"] != int(row[1])
                    or receipt["uncertainty_basis_points"] != int(row[2])
                    or receipt["components"] != _json_object(row[3])
                ):
                    raise DataFoundationError(
                        "opportunity_score_receipt_invalid",
                        "stored opportunity score receipt does not bind its corpus projection",
                        500,
                    )
                result.append({**receipt, "current": bool(row[5])})
                continue
            result.append({
                "policy_version": row[0],
                "total_basis_points": int(row[1]),
                "uncertainty_basis_points": int(row[2]),
                "components": _json_object(row[3]),
                "score_sha256": row[4],
                "current": bool(row[5]),
                "receipt_status": "legacy_projection_without_full_score_receipt",
            })
        return result

    def _opportunity_job_state(
        self, opportunity_id: str
    ) -> Tuple[
        Optional[Dict[str, Any]],
        Optional[Dict[str, Any]],
        Optional[Dict[str, Any]],
    ]:
        """Project the newest verified marker and draft jobs for one opportunity."""

        candidates: List[Tuple[str, str, Dict[str, Any]]] = []
        if self._validate_job_roots(create=False):
            for path in self._jobs_root.glob("*.json"):
                if not path.is_file() or path.is_symlink():
                    continue
                job = self._read_job(path)
                operation = str(job.get("operation", ""))
                if operation not in {"mark", "draft"}:
                    continue
                result = job.get("result")
                if not isinstance(result, Mapping):
                    continue
                marker_value: Any = result.get("marker")
                if operation == "draft":
                    forge_value = result.get("forge")
                    if isinstance(forge_value, Mapping):
                        marker_value = forge_value.get("marker")
                if not isinstance(marker_value, Mapping):
                    continue
                try:
                    marker = validate_card_opportunity_marker(marker_value)
                except CardForgeError as exc:
                    raise DataFoundationError(
                        "stored_marker_receipt_invalid",
                        "stored Card marker receipt does not verify",
                        500,
                    ) from exc
                if marker["opportunity_id"] != opportunity_id:
                    continue
                candidates.append(
                    (str(job.get("created_at", "")), operation, dict(result))
                )
        candidates.sort(key=lambda item: item[0])
        marker: Optional[Dict[str, Any]] = None
        forge: Optional[Dict[str, Any]] = None
        draft: Optional[Dict[str, Any]] = None
        for _, operation, result in candidates:
            if operation == "mark":
                marker = validate_card_opportunity_marker(result["marker"])
            else:
                forge_value = result.get("forge")
                if not isinstance(forge_value, Mapping):
                    continue
                forge = dict(forge_value)
                forge_marker = forge.get("marker")
                if isinstance(forge_marker, Mapping):
                    marker = validate_card_opportunity_marker(forge_marker)
                forge_id = forge.get("forge_id")
                draft = {
                    "draft_id": forge_id,
                    "status": forge.get("status", "blocked"),
                    "missing_content": (
                        marker.get("missing_content", []) if marker else []
                    ),
                    "receipt": {
                        "draft_receipt_id": forge_id,
                        "receipt_sha256": forge.get("receipt_sha256"),
                        "status": forge.get("status", "blocked"),
                        "candidate_only": True,
                        "accepted_for_teaching": False,
                        "publication_status": "not_published",
                    },
                }
        return marker, forge, draft

    def opportunities(
        self,
        *,
        source_language: Optional[str] = None,
        target_language: Optional[str] = None,
        truth_status: Optional[str] = None,
        review_status: Optional[str] = None,
        triage_status: Optional[str] = None,
        limit: int = 25,
        cursor: Optional[str] = None,
    ) -> Dict[str, Any]:
        source = None if source_language is None else _language(source_language, "source_language")
        target = None if target_language is None else _language(target_language, "target_language")
        limit = _bounded_int(limit, "limit", maximum=MAX_LIST_LIMIT)
        filters = {
            "source_language": source,
            "target_language": target,
            "truth_status": truth_status,
            "review_status": review_status,
            "triage_status": triage_status,
        }
        after = _decode_cursor(cursor, filters, 1)
        after_id = "" if after is None else _text(after[0], "cursor")
        where = ["o.opportunity_id>?"]
        parameters: List[Any] = [after_id]
        for field, value in (
            ("o.source_language", source),
            ("o.target_language", target),
            ("o.truth_status", truth_status),
            ("o.review_status", review_status),
            ("t.triage_status", triage_status),
        ):
            if value is not None:
                _text(value, field.split(".")[-1], maximum=80)
                where.append(field + "=?")
                parameters.append(value)
        parameters.append(limit + 1)
        connection = self.corpus.connect()
        try:
            rows = list(
                connection.execute(
                    "SELECT o.*,t.triage_status,t.decision_version,"
                    "(SELECT COUNT(*) FROM opportunity_scores s WHERE s.opportunity_id=o.opportunity_id) score_count,"
                    "(SELECT total_basis_points FROM opportunity_scores s WHERE s.opportunity_id=o.opportunity_id AND s.is_current=1) current_score,"
                    "(SELECT uncertainty_basis_points FROM opportunity_scores s WHERE s.opportunity_id=o.opportunity_id AND s.is_current=1) current_uncertainty,"
                    "(SELECT receipt_json FROM opportunity_scores s WHERE s.opportunity_id=o.opportunity_id AND s.is_current=1) current_score_receipt "
                    "FROM opportunities o LEFT JOIN opportunity_triage_inputs t ON t.opportunity_id=o.opportunity_id "
                    "WHERE " + " AND ".join(where) + " ORDER BY o.opportunity_id LIMIT ?",
                    tuple(parameters),
                )
            )
            items = []
            for row in rows[:limit]:
                item = self._opportunity_from_row(row)
                score_count = int(row["score_count"])
                obligations = item["evidence_obligations"]
                current_score: Optional[Dict[str, Any]] = None
                if row["current_score_receipt"] is not None:
                    try:
                        current_score = validate_value_score(
                            json.loads(str(row["current_score_receipt"]))
                        )
                    except (
                        OpportunityEvaluationError,
                        ValueError,
                        TypeError,
                        json.JSONDecodeError,
                    ) as exc:
                        raise DataFoundationError(
                            "opportunity_score_receipt_invalid",
                            "stored opportunity score receipt does not verify",
                            500,
                        ) from exc
                    if current_score["opportunity_id"] != item["opportunity_id"]:
                        raise DataFoundationError(
                            "opportunity_score_receipt_invalid",
                            "stored opportunity score receipt does not bind its opportunity",
                            500,
                        )
                elif score_count:
                    current_score = {
                        "total_basis_points": row["current_score"],
                        "uncertainty_basis_points": row["current_uncertainty"],
                        "receipt_status": "legacy_projection_without_full_score_receipt",
                    }
                item.update(
                    {
                        "score": current_score,
                        "triage": {
                            "status": row["triage_status"] or "untriaged",
                            "version": int(row["decision_version"] or 0),
                            "privacy_class": "local_private",
                            "export_class": "never",
                        },
                        "value": {
                            "score_basis_points": row["current_score"],
                            "uncertainty_basis_points": row["current_uncertainty"],
                            "score_versions": score_count,
                        },
                        "states": {
                            "historical": score_count > 1,
                            "current": score_count > 0,
                            "partial": bool(obligations),
                            "stale": score_count == 0,
                            "quarantined": item["truth_status"] == "resource_gap",
                            "uncalibrated": item["review_status"] != "bilingual_reviewed_candidate",
                        },
                    }
                )
                items.append(item)
        finally:
            connection.close()
        next_cursor = None
        if len(rows) > limit:
            next_cursor = _encode_cursor(filters, [rows[limit - 1]["opportunity_id"]])
        return {
            "ok": True,
            "schema_version": OPPORTUNITY_LIST_SCHEMA,
            "truth_status": "candidate_projection" if items else "no_candidates",
            "items": items,
            "opportunities": items,
            "count": len(items),
            "limit": limit,
            "next_cursor": next_cursor,
            "page": {"limit": limit, "next_cursor": next_cursor},
            "filters": filters,
            "bounded": True,
            "candidate_only": True,
            "accepted_for_teaching": False,
        }

    def opportunity(self, opportunity_id: str) -> Dict[str, Any]:
        opportunity_id = _text(opportunity_id, "opportunity_id", maximum=512)
        connection = self.corpus.connect()
        try:
            row = connection.execute(
                "SELECT * FROM opportunities WHERE opportunity_id=?", (opportunity_id,)
            ).fetchone()
            if row is None:
                raise DataFoundationError("opportunity_not_found", "opportunity was not found", 404)
            opportunity = self._opportunity_from_row(row)
            scores = self._opportunity_scores(connection, opportunity_id)
            triage = connection.execute(
                "SELECT decision_version,triage_status,decision_sha256 FROM opportunity_triage_inputs "
                "WHERE opportunity_id=?",
                (opportunity_id,),
            ).fetchone()
        finally:
            connection.close()
        history = self.registry.history(opportunity_id)
        latest_action = history[-1]["action"] if history else None
        safe_history = [
            {
                "version": item["action"]["sequence"],
                "action": item["action"]["action"],
                "occurred_at": item["action"]["occurred_at"],
                "reason_code": item["action"]["reason_code"],
                "actor_id": item["action"]["actor_id"],
                "evidence_ids": list(item["action"]["evidence_ids"]),
                "evidence_count": len(item["action"]["evidence_ids"]),
            }
            for item in history
        ]
        current_decision = (
            None
            if latest_action is None
            else {
                "version": latest_action["sequence"],
                "decision_version": latest_action["sequence"],
                "action": latest_action["action"],
                "status": ACTION_TRIAGE_STATUS[latest_action["action"]],
                "triage_status": ACTION_TRIAGE_STATUS[latest_action["action"]],
                "occurred_at": latest_action["occurred_at"],
                "reason_code": latest_action["reason_code"],
                "actor_id": latest_action["actor_id"],
                "evidence_ids": list(latest_action["evidence_ids"]),
                "privacy_class": "local_private",
                "export_class": "never",
            }
        )
        current_score = next(
            (item for item in scores if item.get("current") is True), None
        )
        marker, forge, draft = self._opportunity_job_state(opportunity_id)
        return {
            "ok": True,
            "schema_version": OPPORTUNITY_DETAIL_SCHEMA,
            "opportunity": opportunity,
            "scores": scores,
            "score": current_score,
            "triage": None
            if triage is None
            else {
                "version": int(triage[0]),
                "status": triage[1],
                "decision_sha256": triage[2],
                "privacy_class": "local_private",
                "export_class": "never",
            },
            "triage_history": safe_history,
            "current_decision": current_decision,
            "decision_history": safe_history,
            "marker_receipt": marker,
            "forge": forge if forge is not None else marker,
            "draft": draft,
            "states": {
                "historical": len(scores) > 1,
                "current": bool(scores),
                "partial": bool(opportunity["evidence_obligations"]),
                "stale": not scores,
                "quarantined": opportunity["truth_status"] == "resource_gap",
                "uncalibrated": opportunity["review_status"] != "bilingual_reviewed_candidate",
            },
            "candidate_only": True,
            "accepted_for_teaching": False,
            "publication_status": "not_published",
        }

    def discover(self, command: Mapping[str, Any], idempotency_key: Optional[str]) -> Dict[str, Any]:
        item = _closed(command, ("max_source_senses_per_language", "dry_run", "offline"), "discovery_command")
        dry_run = item.get("dry_run", False)
        offline = item.get("offline", True)
        if not isinstance(dry_run, bool) or not isinstance(offline, bool):
            raise DataFoundationError("invalid_discovery_command", "dry_run and offline must be boolean")
        if offline is not True:
            raise DataFoundationError("offline_required", "discovery is local-only")
        limit = _bounded_int(item.get("max_source_senses_per_language", 50), "max_source_senses_per_language", maximum=50)
        if not dry_run:
            if idempotency_key is None:
                raise DataFoundationError("idempotency_key_required", "stored discovery requires an idempotency key")
            replay = self._existing_job("discover", idempotency_key, item)
            if replay is not None:
                return {**replay["result"], "job": self._job_summary(replay)}
        _, evidence = self._catalogs()
        if dry_run:
            with tempfile.TemporaryDirectory(prefix="hapa-language-discovery-plan-") as temporary:
                index = OpportunityEvidenceIndex(Path(temporary) / "evidence.sqlite", mode="production", source_catalog=evidence)
                run = GapDiscoveryEngine(index).discover_all_directions(max_source_senses_per_language=limit)
        else:
            self._real_directory(self._foundation_root, create=True)
            index = OpportunityEvidenceIndex(
                self.state_root / "data-foundation" / "opportunity-evidence.sqlite",
                mode="production",
                source_catalog=evidence,
            )
            run = GapDiscoveryEngine(index).discover_all_directions(max_source_senses_per_language=limit)
        result = {
            "ok": True,
            "schema_version": DISCOVERY_SCHEMA,
            "status": "planned" if dry_run else "completed",
            "dry_run": dry_run,
            "offline": True,
            "run": run,
            "persisted_opportunity_count": 0,
            "fixture_promoted_count": 0,
            "candidate_only": True,
            "accepted_for_teaching": False,
        }
        if dry_run:
            return result
        stored = self._store_job("discover", str(idempotency_key), item, result)
        return {**stored["result"], "job": self._job_summary(stored)}

    def rank(self, command: Mapping[str, Any]) -> Dict[str, Any]:
        item = _closed(command, ("items", "limit", "dry_run", "offline"), "rank_command")
        rows = item.get("items")
        if not isinstance(rows, list) or len(rows) > MAX_RANK_ITEMS:
            raise DataFoundationError("invalid_rank_items", "items must be an array of at most 500 values")
        if item.get("offline", True) is not True:
            raise DataFoundationError("offline_required", "ranking is local-only")
        dry_run = item.get("dry_run", True)
        if not isinstance(dry_run, bool):
            raise DataFoundationError("invalid_dry_run", "dry_run must be boolean")
        limit = _bounded_int(item.get("limit", 100), "limit", maximum=100)
        scores = []
        for value in rows:
            if isinstance(value, Mapping) and value.get("schema_version") == "hapa.language.opportunity-value-score.v1":
                scores.append(validate_value_score(value))
            elif isinstance(value, Mapping):
                scores.append(score_opportunity(value))
            else:
                raise DataFoundationError("invalid_rank_items", "every item must be an object")
        ranking = rank_opportunities(scores, limit=limit)
        stored = 0
        if not dry_run:
            for score in scores:
                self.corpus.put_score(
                    {
                        "opportunity_id": score["opportunity_id"],
                        "policy_version": score["policy_version"],
                        "total_basis_points": score["total_basis_points"],
                        "uncertainty_basis_points": score[
                            "uncertainty_basis_points"
                        ],
                        "components": score["components"],
                        "receipt": score,
                    }
                )
                stored += 1
        return {
            "ok": True,
            "schema_version": RANK_SCHEMA,
            "dry_run": dry_run,
            "offline": True,
            "policy": value_policy(),
            "ranking": ranking,
            "triage_projection": triage_ranking(ranking),
            "stored_score_count": stored,
            "candidate_only": True,
            "accepted_for_teaching": False,
        }

    def triage(self, opportunity_id: str, command: Mapping[str, Any], key: Optional[str]) -> Dict[str, Any]:
        self.opportunity(opportunity_id)
        item = _closed(
            command,
            ("expected_version", "occurred_at", "actor_id", "action", "reason_code", "evidence_ids", "extensions", "dry_run"),
            "triage_command",
        )
        if key is None:
            raise DataFoundationError("idempotency_key_required", "triage requires an idempotency key")
        expected = item.get("expected_version")
        if isinstance(expected, bool) or not isinstance(expected, int) or expected < 0:
            raise DataFoundationError("invalid_expected_version", "expected_version must be nonnegative")
        dry_run = item.get("dry_run", False)
        if not isinstance(dry_run, bool):
            raise DataFoundationError("invalid_dry_run", "dry_run must be boolean")
        action = validate_triage_action(
            {
                "schema_version": ACTION_SCHEMA,
                "action_id": stable_action_id(opportunity_id, key),
                "opportunity_id": opportunity_id,
                "sequence": expected + 1,
                "expected_version": expected,
                "idempotency_key": key,
                "occurred_at": item.get("occurred_at"),
                "actor_id": item.get("actor_id"),
                "action": item.get("action"),
                "reason_code": item.get("reason_code"),
                "evidence_ids": item.get("evidence_ids", []),
                "privacy_class": "local_private",
                "export_class": "never",
                "publication_side_effect": False,
                "accepted_for_teaching": False,
                "extensions": item.get("extensions", {}),
            }
        )
        if dry_run:
            current = len(self.registry.history(opportunity_id))
            if current != expected:
                raise DataFoundationError("stale_version", "stored triage version has changed", 409)
            return {
                "ok": True,
                "schema_version": TRIAGE_PLAN_SCHEMA,
                "status": "validated_no_write",
                "action": action,
                "dry_run": True,
                "privacy_class": "local_private",
                "export_class": "never",
                "candidate_only": True,
                "accepted_for_teaching": False,
            }
        return {"ok": True, **self.registry.record(action)}

    def _forge_inputs(self, opportunity_id: str, command: Mapping[str, Any]) -> Tuple[Dict[str, Any], Dict[str, Any], Optional[Dict[str, Any]], Dict[str, Any]]:
        detail = self.opportunity(opportunity_id)
        score = command.get("value_score")
        if not isinstance(score, Mapping):
            raise DataFoundationError("value_score_required", "an exact validated value_score is required")
        normalized_score = validate_value_score(score)
        if normalized_score["opportunity_id"] != opportunity_id:
            raise DataFoundationError("opportunity_mismatch", "value score belongs to another opportunity", 409)
        content = command.get("content", {})
        if not isinstance(content, Mapping):
            raise DataFoundationError("invalid_content", "content must be an object")
        action = command.get("triage_action")
        normalized_action: Optional[Dict[str, Any]] = None
        if action is not None:
            if not isinstance(action, Mapping):
                raise DataFoundationError("invalid_triage_action", "triage_action must be an object")
            normalized_action = validate_triage_action(action)
        else:
            history = self.registry.history(opportunity_id)
            if history:
                normalized_action = history[-1]["action"]
        return (
            self._card_forge_opportunity(detail["opportunity"]),
            normalized_score,
            normalized_action,
            dict(content),
        )

    def _current_forge_inputs(
        self, opportunity_id: str
    ) -> Tuple[
        Dict[str, Any],
        Dict[str, Any],
        Optional[Dict[str, Any]],
        Dict[str, Any],
    ]:
        """Resolve compact UI inputs only from exact durable local state."""

        detail = self.opportunity(opportunity_id)
        score_value = detail.get("score")
        if not isinstance(score_value, Mapping) or score_value.get(
            "receipt_status"
        ) == "legacy_projection_without_full_score_receipt":
            raise DataFoundationError(
                "current_value_score_required",
                "compact Card operations require a stored full current value-score receipt",
                409,
            )
        score_basis = dict(score_value)
        score_basis.pop("current", None)
        try:
            score = validate_value_score(score_basis)
        except OpportunityEvaluationError as exc:
            raise DataFoundationError(
                "current_value_score_invalid",
                "stored current value-score receipt does not validate",
                500,
            ) from exc
        stored_opportunity = detail["opportunity"]
        extensions = stored_opportunity.get("extensions", {})
        stored_content: Any = {}
        if isinstance(extensions, Mapping):
            stored_content = extensions.get("hapa.language.card-forge-content", {})
        if not isinstance(stored_content, Mapping):
            raise DataFoundationError(
                "stored_forge_content_invalid",
                "stored candidate content is invalid",
                500,
            )
        content = json.loads(canonical_json(dict(stored_content)))
        history = self.registry.history(opportunity_id)
        action = history[-1]["action"] if history else None
        return self._card_forge_opportunity(stored_opportunity), score, action, content

    @staticmethod
    def _compact_content(
        content: Mapping[str, Any], inputs: Mapping[str, Any]
    ) -> Dict[str, Any]:
        item = _closed(
            inputs,
            (
                "natural_target_explanation",
                "pronunciation_evidence_ids",
                "rights_cleared_context_ids",
                "register_scope",
            ),
            "content_inputs",
        )
        result = json.loads(canonical_json(dict(content)))
        if item and not result:
            raise DataFoundationError(
                "stored_forge_content_required",
                "compact draft inputs can refine but cannot invent a Card content packet",
                409,
            )
        if "natural_target_explanation" in item:
            result["natural_explanation"] = _text(
                item["natural_target_explanation"],
                "natural_target_explanation",
                maximum=10000,
            )
        if "register_scope" in item:
            register = result.get("register")
            if not isinstance(register, Mapping):
                raise DataFoundationError(
                    "stored_register_required",
                    "register scope can refine only an existing register packet",
                    409,
                )
            result["register"] = dict(register)
            result["register"]["scope_note"] = _text(
                item["register_scope"], "register_scope", maximum=4096
            )
        for field in (
            "pronunciation_evidence_ids",
            "rights_cleared_context_ids",
        ):
            if field not in item:
                continue
            values = item[field]
            if not isinstance(values, list):
                raise DataFoundationError(
                    "invalid_%s" % field, "%s must be an array" % field
                )
            normalized = sorted(
                {_text(value, field, maximum=512) for value in values}
            )
            if len(normalized) != len(values):
                raise DataFoundationError(
                    "invalid_%s" % field,
                    "%s must not contain duplicates" % field,
                )
            if field == "pronunciation_evidence_ids":
                pronunciation = result.get("pronunciation")
                if not isinstance(pronunciation, Mapping):
                    raise DataFoundationError(
                        "stored_pronunciation_required",
                        "pronunciation evidence can refine only an existing pronunciation packet",
                        409,
                    )
                result["pronunciation"] = dict(pronunciation)
                result["pronunciation"]["evidence_ids"] = normalized
                evidence = result.get("evidence_ids", [])
                if not isinstance(evidence, list):
                    raise DataFoundationError(
                        "stored_forge_content_invalid",
                        "stored candidate evidence is invalid",
                        500,
                    )
                result["evidence_ids"] = sorted(set(evidence) | set(normalized))
            else:
                extensions = result.get("extensions", {})
                if not isinstance(extensions, Mapping):
                    raise DataFoundationError(
                        "stored_forge_content_invalid",
                        "stored candidate extensions are invalid",
                        500,
                    )
                result["extensions"] = dict(extensions)
                result["extensions"][
                    "hapa.language.rights-cleared-context-ids"
                ] = normalized
        return result

    def _latest_stored_marker(
        self, opportunity_id: str, marker_id: str
    ) -> Dict[str, Any]:
        marker, _, _ = self._opportunity_job_state(opportunity_id)
        if marker is None or marker.get("marker_id") != marker_id:
            raise DataFoundationError(
                "marker_receipt_not_found",
                "the exact latest stored marker receipt was not found",
                409,
            )
        return marker

    def mark(self, opportunity_id: str, command: Mapping[str, Any], key: Optional[str]) -> Dict[str, Any]:
        item = _closed(
            command,
            (
                "value_score",
                "triage_action",
                "content",
                "actor_id",
                "expected_version",
                "reason_code",
                "evidence_ids",
                "dry_run",
            ),
            "mark_command",
        )
        dry_run = item.get("dry_run", False)
        if not isinstance(dry_run, bool):
            raise DataFoundationError("invalid_dry_run", "dry_run must be boolean")
        legacy = any(
            field in item for field in ("value_score", "triage_action", "content")
        )
        compact = any(
            field in item
            for field in ("actor_id", "expected_version", "reason_code", "evidence_ids")
        )
        if legacy and compact:
            raise DataFoundationError(
                "ambiguous_mark_command",
                "mark command cannot mix exact-packet and compact fields",
            )
        job_command = {"opportunity_id": opportunity_id, "command": item}
        if not dry_run:
            if key is None:
                raise DataFoundationError("idempotency_key_required", "stored marking requires an idempotency key")
            replay = self._existing_job("mark", key, job_command)
            if replay is not None:
                return {**replay["result"], "job": self._job_summary(replay)}
        decision_receipt: Optional[Dict[str, Any]] = None
        if legacy:
            opportunity, score, action, content = self._forge_inputs(
                opportunity_id, item
            )
            marker = inspect_card_opportunity(
                opportunity, score, triage_action=action, content=content
            )
        else:
            opportunity, score, _, content = self._current_forge_inputs(
                opportunity_id
            )
            expected = item.get("expected_version")
            if isinstance(expected, bool) or not isinstance(expected, int) or expected < 0:
                raise DataFoundationError(
                    "invalid_expected_version",
                    "expected_version must be nonnegative",
                )
            history = self.registry.history(opportunity_id)
            if len(history) != expected:
                raise DataFoundationError(
                    "stale_version", "stored triage version has changed", 409
                )
            supplied_evidence = item.get("evidence_ids")
            if not isinstance(supplied_evidence, list):
                raise DataFoundationError(
                    "invalid_evidence_ids", "evidence_ids must be an array"
                )
            requested = set(supplied_evidence)
            required = set(opportunity["lexical_evidence_ids"])
            required.update(opportunity["usage_evidence_ids"])
            required.update(opportunity["counterevidence_ids"])
            if not required.issubset(requested):
                raise DataFoundationError(
                    "mark_evidence_incomplete",
                    "compact marking must bind every opportunity evidence ID",
                    409,
                )
            content_evidence = content.get("evidence_ids", [])
            if not isinstance(content_evidence, list):
                raise DataFoundationError(
                    "stored_forge_content_invalid",
                    "stored candidate evidence is invalid",
                    500,
                )
            action_key = key or "opportunity-mark-dry-run"
            action = validate_triage_action(
                {
                    "schema_version": ACTION_SCHEMA,
                    "action_id": stable_action_id(opportunity_id, action_key),
                    "opportunity_id": opportunity_id,
                    "sequence": expected + 1,
                    "expected_version": expected,
                    "idempotency_key": action_key,
                    "occurred_at": datetime.now(timezone.utc)
                    .isoformat(timespec="milliseconds")
                    .replace("+00:00", "Z"),
                    "actor_id": item.get("actor_id"),
                    "action": "mark_card_candidate",
                    "reason_code": item.get("reason_code"),
                    "evidence_ids": sorted(requested | set(content_evidence)),
                    "privacy_class": "local_private",
                    "export_class": "never",
                    "publication_side_effect": False,
                    "accepted_for_teaching": False,
                    "extensions": {
                        "ui_surface": "opportunity_lab",
                        "authority_boundary": "candidate_only_local_private",
                        "compact_command": True,
                    },
                }
            )
            premarker = inspect_card_opportunity(
                opportunity, score, content=content
            )
            marker = premarker
            if premarker["marking_allowed"]:
                marker = inspect_card_opportunity(
                    opportunity,
                    score,
                    triage_action=action,
                    content=content,
                )
                if not marker["drafting_allowed"]:
                    raise DataFoundationError(
                        "generated_marker_action_invalid",
                        "generated marker action did not bind the candidate packet",
                        500,
                    )
                if not dry_run:
                    decision_receipt = self.registry.record(action)
        result = {
            "ok": True,
            "schema_version": MARK_SCHEMA,
            "status": (
                "validated_no_write"
                if dry_run
                else "candidate_marker_recorded"
                if marker["marking_allowed"]
                else "blocked_marker_receipt_recorded"
            ),
            "dry_run": dry_run,
            "marker": marker,
            "marker_receipt": marker,
            "decision_receipt": decision_receipt,
            "candidate_only": True,
            "accepted_for_teaching": False,
            "publication_status": "not_published",
            "publication_side_effect": False,
        }
        if dry_run:
            return result
        assert key is not None
        stored = self._store_job("mark", key, job_command, result)
        return {**stored["result"], "job": self._job_summary(stored)}

    def draft(self, opportunity_id: str, command: Mapping[str, Any], key: Optional[str]) -> Dict[str, Any]:
        item = _closed(
            command,
            (
                "value_score",
                "triage_action",
                "content",
                "marker_receipt_id",
                "content_inputs",
                "dry_run",
            ),
            "draft_command",
        )
        dry_run = item.get("dry_run", False)
        if not isinstance(dry_run, bool):
            raise DataFoundationError("invalid_dry_run", "dry_run must be boolean")
        legacy = any(
            field in item for field in ("value_score", "triage_action", "content")
        )
        compact = any(
            field in item for field in ("marker_receipt_id", "content_inputs")
        )
        if legacy and compact:
            raise DataFoundationError(
                "ambiguous_draft_command",
                "draft command cannot mix exact-packet and compact fields",
            )
        job_command = {"opportunity_id": opportunity_id, "command": item}
        if not dry_run:
            if key is None:
                raise DataFoundationError("idempotency_key_required", "stored drafting requires an idempotency key")
            replay = self._existing_job("draft", key, job_command)
            if replay is not None:
                return {**replay["result"], "job": self._job_summary(replay)}
        if legacy:
            opportunity, score, action, content = self._forge_inputs(
                opportunity_id, item
            )
        else:
            marker_id = _text(
                item.get("marker_receipt_id"),
                "marker_receipt_id",
                maximum=512,
            )
            stored_marker = self._latest_stored_marker(opportunity_id, marker_id)
            opportunity, score, action, stored_content = self._current_forge_inputs(
                opportunity_id
            )
            content_inputs = item.get("content_inputs", {})
            if not isinstance(content_inputs, Mapping):
                raise DataFoundationError(
                    "invalid_content_inputs", "content_inputs must be an object"
                )
            content = self._compact_content(stored_content, content_inputs)
            if action is None or action.get("action") != "mark_card_candidate":
                raise DataFoundationError(
                    "marker_action_required",
                    "compact drafting requires the durable marker action",
                    409,
                )
            recomputed = inspect_card_opportunity(
                opportunity, score, triage_action=action, content=content
            )
            if recomputed != stored_marker:
                raise DataFoundationError(
                    "marker_receipt_stale",
                    "candidate inputs changed after marking; mark the exact packet again",
                    409,
                )
        forge = forge_card_candidate(opportunity, score, triage_action=action, content=content)
        draft_receipt = {
            "draft_receipt_id": forge.get("forge_id"),
            "receipt_sha256": forge.get("receipt_sha256"),
            "status": forge.get("status"),
            "candidate_only": True,
            "accepted_for_teaching": False,
            "publication_status": "not_published",
        }
        result = {
            "ok": True,
            "schema_version": DRAFT_SCHEMA,
            "status": (
                "validated_no_write"
                if dry_run
                else "candidate_draft_recorded"
                if forge["status"] == "proposal_ready"
                else "blocked_draft_receipt_recorded"
            ),
            "dry_run": dry_run,
            "forge": forge,
            "draft": {
                "draft_id": forge.get("forge_id"),
                "status": forge.get("status"),
                "missing_content": forge.get("marker", {}).get(
                    "missing_content", []
                ),
                "receipt": draft_receipt,
            },
            "draft_receipt": draft_receipt,
            "candidate_only": True,
            "accepted_for_teaching": False,
            "publication_status": "not_published",
            "publication_side_effect": False,
            "authoritative_card_created": False,
        }
        if dry_run:
            return result
        assert key is not None
        stored = self._store_job("draft", key, job_command, result)
        return {**stored["result"], "job": self._job_summary(stored)}

    def _backup_ids(self) -> List[str]:
        if not self._backup_root.exists() or self._backup_root.is_symlink() or not self._backup_root.is_dir():
            return []
        return sorted(
            item.name for item in self._backup_root.iterdir()
            if item.is_dir() and not item.is_symlink() and SAFE_ID.fullmatch(item.name)
        )

    def _backup_manager(self) -> FullDataBackupManager:
        return FullDataBackupManager(
            self.state_root,
            catalog_paths={
                "wikidict-source-catalog": self._wikidict_catalog_path,
                "evidence-source-catalog": self._evidence_catalog_path,
            },
        )

    def full_backup_create(self, command: Mapping[str, Any], key: Optional[str]) -> Dict[str, Any]:
        item = _closed(
            command,
            ("backup_id", "storage_intent", "copy_strategy", "source_offline", "dry_run", "offline"),
            "full_backup_command",
        )
        backup_id = _safe_id(item.get("backup_id"), "backup_id")
        storage_intent = item.get("storage_intent", "auto")
        copy_strategy = item.get("copy_strategy", "auto")
        source_offline = item.get("source_offline", False)
        dry_run = item.get("dry_run", False)
        offline = item.get("offline", True)
        if storage_intent not in {"auto", "same_device", "independent_storage"}:
            raise DataFoundationError("invalid_storage_intent", "storage intent is invalid")
        if copy_strategy not in {"auto", "byte_copy", "apfs_clone"}:
            raise DataFoundationError("invalid_copy_strategy", "copy strategy is invalid")
        if not isinstance(source_offline, bool) or not isinstance(dry_run, bool) or offline is not True:
            raise DataFoundationError("invalid_full_backup_command", "backup booleans are invalid or offline is false")
        plan = {
            "ok": True,
            "schema_version": BACKUP_PLAN_SCHEMA,
            "backup_id": backup_id,
            "storage_intent": storage_intent,
            "copy_strategy": copy_strategy,
            "source_offline": source_offline,
            "dry_run": dry_run,
            "offline": True,
            "destination_selected_by_service": True,
            "caller_selected_path": False,
            "device_loss_protection_inferred": False,
            "logical_size_policy": "explicit_large_foundation_ceiling",
            "logical_size_ceiling_bytes": DEFAULT_MAX_LOGICAL_BYTES,
            "absolute_supported_ceiling_bytes": ABSOLUTE_MAX_LOGICAL_BYTES,
            "untouched_reserve_bytes": DEFAULT_RESERVE_BYTES,
            "live_free_space_measured_at_execution": not dry_run,
            "free_space_inferred_from_logical_size_ceiling": False,
        }
        if dry_run:
            return {**plan, "status": "validated_no_write"}
        if key is None:
            raise DataFoundationError("idempotency_key_required", "backup creation requires an idempotency key")
        replay = self._existing_job("full-backup-create", key, item)
        if replay is not None:
            return {**replay["result"], "job": self._job_summary(replay)}
        self._backup_root.mkdir(parents=True, exist_ok=True, mode=0o700)
        result = self._backup_manager().create(
            self._backup_root / backup_id,
            operation_id=key,
            storage_intent=str(storage_intent),
            copy_strategy=str(copy_strategy),
            source_offline=source_offline,
        )
        safe_result = {name: value for name, value in result.items() if name != "path"}
        response = {**plan, "status": "completed", "dry_run": False, "backup": safe_result}
        stored = self._store_job("full-backup-create", key, item, response)
        return {**stored["result"], "job": self._job_summary(stored)}

    def full_backup_verify(self, command: Mapping[str, Any]) -> Dict[str, Any]:
        item = _closed(command, ("backup_id", "offline"), "full_backup_verify_command")
        backup_id = _safe_id(item.get("backup_id"), "backup_id")
        if item.get("offline", True) is not True:
            raise DataFoundationError("offline_required", "backup verification is local-only")
        path = self._backup_root / backup_id
        if not path.exists():
            raise DataFoundationError("full_backup_not_found", "full-data backup was not found", 404)
        result = self._backup_manager().verify(path)
        safe = dict(result)
        safe.pop("path", None)
        return {
            "ok": result.get("ok") is True,
            "schema_version": "hapa.language.full-data-backup-verification.v1",
            "backup_id": backup_id,
            "verification": safe,
            "offline": True,
            "caller_selected_path": False,
        }


def translate_data_foundation_error(exc: Exception) -> DataFoundationError:
    """Minimize lower-layer errors without leaking local paths or internals."""

    if isinstance(exc, DataFoundationError):
        return exc
    if isinstance(exc, CurrentRefreshProjectionError):
        return DataFoundationError(
            exc.code,
            "current-refresh projection could not be verified",
            503,
        )
    if isinstance(exc, OpportunityRegistryError):
        status = 409 if exc.code in {"compare_and_set", "idempotency_conflict", "projection_pending"} else 400
        return DataFoundationError(exc.code, "opportunity triage operation failed", status)
    if isinstance(exc, (OpportunityEvaluationError, OpportunityEvidenceError, GapDiscoveryError, CardForgeError)):
        code = getattr(exc, "code", "data_foundation_validation_failed")
        message = getattr(exc, "message", "data-foundation input did not validate")
        return DataFoundationError(str(code), str(message), 400)
    if isinstance(exc, CorpusError):
        return DataFoundationError("corpus_operation_failed", "local corpus operation failed", 409)
    if isinstance(exc, FullDataBackupError):
        return DataFoundationError(exc.code, "full-data backup operation failed", 409)
    return DataFoundationError("data_foundation_operation_failed", "data-foundation operation failed", 500)


__all__ = ["DataFoundationError", "DataFoundationService", "translate_data_foundation_error"]
