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
)
from .corpus import CorpusError, CorpusStore
from .evidence_catalog import validate_evidence_source_catalog
from .events import canonical_json
from .full_data_backup import FullDataBackupError, FullDataBackupManager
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
    OpportunityDecisionRegistry,
    OpportunityRegistryError,
    stable_action_id,
    validate_triage_action,
)
from .wikidict_catalog import (
    project_wikidict_coverage,
    validate_wikidict_source_catalog,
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
                    ("titles", "titles"),
                    ("directed_edges", "directed_edges"),
                    ("opportunities", "opportunities"),
                    ("scores", "opportunity_scores"),
                    ("triage_decisions", "opportunity_triage_inputs"),
                )
            }
        finally:
            connection.close()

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
        current_audit = self.data_root.parent / "docs" / "audits" / "2026-07-16-wikidict-current-capacity.json"
        current: Dict[str, Any] = {
            "status": "not_acquired",
            "queryable": False,
            "network_used": False,
        }
        if current_audit.is_file() and not current_audit.is_symlink():
            audit = _read_json(current_audit)
            capacity = audit.get("capacity", {})
            conclusion = audit.get("conclusion", {})
            current = {
                "status": capacity.get("result", "capacity_blocked"),
                "queryable": False,
                "network_used": False,
                "required_free_bytes": capacity.get("minimum_free_before_start_bytes"),
                "observed_free_bytes": capacity.get("free_bytes"),
                "shortfall_bytes": capacity.get("shortfall_bytes"),
                "truth_status": conclusion.get("truth_status"),
                "audit_sha256": _digest(audit),
            }
        result = {
            "ok": True,
            "schema_version": STATUS_SCHEMA,
            "languages": list(CORE_LANGUAGES),
            "directed_pair_count": 30,
            "corpus": {
                **counts,
                "historical_snapshot_status": "local_verified" if counts["datasets"] else "not_imported",
                "current_snapshot": current,
                "network_required_for_reads": False,
            },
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
                "production_status": discovery_readiness["status"],
                "uncalibrated_opportunities": counts["opportunities"],
                "fixture_promotion_allowed": False,
                "accepted_for_teaching": False,
            },
            "jobs": {"count": jobs["count"], "latest": jobs["items"][:5]},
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

    def _opportunity_scores(self, connection: Any, opportunity_id: str) -> List[Dict[str, Any]]:
        rows = list(
            connection.execute(
                "SELECT policy_version,total_basis_points,uncertainty_basis_points,components_json,"
                "score_sha256,is_current FROM opportunity_scores WHERE opportunity_id=? "
                "ORDER BY is_current DESC,policy_version",
                (opportunity_id,),
            )
        )
        return [
            {
                "policy_version": row[0],
                "total_basis_points": int(row[1]),
                "uncertainty_basis_points": int(row[2]),
                "components": _json_object(row[3]),
                "score_sha256": row[4],
                "current": bool(row[5]),
            }
            for row in rows
        ]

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
                    "(SELECT uncertainty_basis_points FROM opportunity_scores s WHERE s.opportunity_id=o.opportunity_id AND s.is_current=1) current_uncertainty "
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
                item.update(
                    {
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
            "items": items,
            "count": len(items),
            "limit": limit,
            "next_cursor": next_cursor,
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
        safe_history = [
            {
                "version": item["action"]["sequence"],
                "action": item["action"]["action"],
                "occurred_at": item["action"]["occurred_at"],
                "reason_code": item["action"]["reason_code"],
                "evidence_count": len(item["action"]["evidence_ids"]),
            }
            for item in history
        ]
        return {
            "ok": True,
            "schema_version": OPPORTUNITY_DETAIL_SCHEMA,
            "opportunity": opportunity,
            "scores": scores,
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
        return {
            "ok": True,
            "schema_version": RANK_SCHEMA,
            "dry_run": dry_run,
            "offline": True,
            "policy": value_policy(),
            "ranking": ranking,
            "triage_projection": triage_ranking(ranking),
            "stored_score_count": 0,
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
        return detail["opportunity"], normalized_score, normalized_action, dict(content)

    def mark(self, opportunity_id: str, command: Mapping[str, Any], key: Optional[str]) -> Dict[str, Any]:
        item = _closed(command, ("value_score", "triage_action", "content", "dry_run"), "mark_command")
        dry_run = item.get("dry_run", False)
        if not isinstance(dry_run, bool):
            raise DataFoundationError("invalid_dry_run", "dry_run must be boolean")
        job_command = {"opportunity_id": opportunity_id, "command": item}
        if not dry_run:
            if key is None:
                raise DataFoundationError("idempotency_key_required", "stored marking requires an idempotency key")
            replay = self._existing_job("mark", key, job_command)
            if replay is not None:
                return {**replay["result"], "job": self._job_summary(replay)}
        opportunity, score, action, content = self._forge_inputs(opportunity_id, item)
        marker = inspect_card_opportunity(opportunity, score, triage_action=action, content=content)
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
        item = _closed(command, ("value_score", "triage_action", "content", "dry_run"), "draft_command")
        dry_run = item.get("dry_run", False)
        if not isinstance(dry_run, bool):
            raise DataFoundationError("invalid_dry_run", "dry_run must be boolean")
        job_command = {"opportunity_id": opportunity_id, "command": item}
        if not dry_run:
            if key is None:
                raise DataFoundationError("idempotency_key_required", "stored drafting requires an idempotency key")
            replay = self._existing_job("draft", key, job_command)
            if replay is not None:
                return {**replay["result"], "job": self._job_summary(replay)}
        opportunity, score, action, content = self._forge_inputs(opportunity_id, item)
        forge = forge_card_candidate(opportunity, score, triage_action=action, content=content)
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
