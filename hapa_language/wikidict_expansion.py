"""Catalog-only planning for WikiDict language expansion.

No language can be added through an ad-hoc argument.  A closed expansion
catalog must describe source custody, rights, freshness, exact registry rows,
and bounded fetch/import/index/backup budgets.  Physical acceptance counts are
never estimated into a registry: callers must supply a measured post-import
oracle before materialization.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import stat
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple, Union

from .events import canonical_json, utc_now
from .wikidict_slices import (
    AVAILABLE,
    ARTIFACT_UNAVAILABLE_IN_PINNED_TREE,
    COVERAGE_TRUTH,
    TARGET_REPOSITORY_UNAVAILABLE,
    TRUTH_BOUNDARY,
    validate_slice_registry,
)


EXPANSION_CATALOG_SCHEMA = "hapa.language.wikidict-expansion-catalog.v1"
EXPANSION_PLAN_SCHEMA = "hapa.language.wikidict-expansion-plan.v1"
EXPANSION_MATERIALIZATION_SCHEMA = "hapa.language.wikidict-expansion-materialization.v1"
_LANGUAGE_RE = re.compile(r"^[A-Za-z]{2,8}(?:-[A-Za-z0-9]{1,8})*$")
_HEX40_RE = re.compile(r"^[0-9a-f]{40}$")
_HEX64_RE = re.compile(r"^[0-9a-f]{64}$")
_SOURCE_STATES = frozenset({"available", "missing_target", "unsupported", "partial"})
_RIGHTS_STATES = frozenset({"exact_pinned", "unverified", "restricted"})
_FRESHNESS_STATES = frozenset({"current", "historical_stale", "unknown"})
_BUDGET_FIELDS = (
    "fetch_bytes",
    "staging_bytes",
    "index_bytes",
    "backup_bytes",
    "fetch_seconds",
    "import_seconds",
    "query_seconds",
    "diff_seconds",
    "backup_seconds",
    "pair_directions",
)
_LIMIT_FIELDS = tuple("max_" + field for field in _BUDGET_FIELDS) + ("minimum_reserve_bytes",)


class WikidictExpansionError(RuntimeError):
    """Expansion catalog or plan validation failed closed."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


def _sha(value: Any) -> str:
    return hashlib.sha256(canonical_json(value).encode("utf-8")).hexdigest()


def _receipt_sha(value: Mapping[str, Any]) -> str:
    return _sha({key: item for key, item in value.items() if key != "receipt_sha256"})


def _closed(value: Any, fields: Sequence[str], label: str) -> Dict[str, Any]:
    if not isinstance(value, Mapping) or set(value) != set(fields):
        raise WikidictExpansionError("expansion_catalog_invalid", label + " fields are not closed")
    try:
        return json.loads(canonical_json(value))
    except (TypeError, ValueError, UnicodeError, RecursionError) as exc:
        raise WikidictExpansionError("expansion_catalog_invalid", label + " is not canonical JSON") from exc


def _text(value: Any, field: str) -> str:
    if not isinstance(value, str) or not value or "\x00" in value:
        raise WikidictExpansionError("expansion_catalog_invalid", field + " must be non-empty text")
    return value


def _language(value: Any, field: str) -> str:
    result = _text(value, field)
    if _LANGUAGE_RE.fullmatch(result) is None:
        raise WikidictExpansionError("expansion_catalog_invalid", field + " is not a language tag")
    return result


def _nonnegative(value: Any, field: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise WikidictExpansionError("expansion_catalog_invalid", field + " must be nonnegative")
    return value


def _validate_record_shape(record: Mapping[str, Any], fields: Sequence[str], label: str) -> Dict[str, Any]:
    return _closed(record, fields, label)


_REPOSITORY_FIELDS = (
    "repository_id",
    "commit_oid",
    "tree_oid",
    "target_language",
    "license_source_path",
    "license_git_blob_oid",
    "readme_source_path",
    "readme_git_blob_oid",
    "metadata",
)
_ARTIFACT_FIELDS = (
    "artifact_id",
    "repository_id",
    "source_path",
    "expected_git_blob_oid",
    "artifact_kind",
    "row_format",
    "source_language",
    "target_language",
    "language",
    "segment",
    "semantic_status",
    "owner_language",
)
_DIRECTION_FIELDS = (
    "source_language",
    "target_language",
    "availability_status",
    "artifact_id",
    "debt_code",
)


def validate_expansion_catalog(value: Any, base_registry: Mapping[str, Any]) -> Dict[str, Any]:
    """Validate the closed catalog without inferring any source or rights fact."""

    base = validate_slice_registry(base_registry)
    root = _closed(
        value,
        (
            "schema_version",
            "catalog_id",
            "version",
            "observed_at",
            "base_registry_sha256",
            "truth_boundary",
            "coverage_truth",
            "limits",
            "candidates",
        ),
        "catalog",
    )
    if (
        root["schema_version"] != EXPANSION_CATALOG_SCHEMA
        or root["base_registry_sha256"] != _sha(base)
        or root["truth_boundary"] != TRUTH_BOUNDARY
        or root["coverage_truth"] != COVERAGE_TRUTH
    ):
        raise WikidictExpansionError("expansion_catalog_invalid", "catalog identity or truth boundary is invalid")
    _text(root["catalog_id"], "catalog_id")
    _text(root["version"], "version")
    _text(root["observed_at"], "observed_at")
    limits = _closed(root["limits"], _LIMIT_FIELDS, "limits")
    limits = {field: _nonnegative(limits[field], "limits." + field) for field in _LIMIT_FIELDS}
    if not isinstance(root["candidates"], list) or not root["candidates"]:
        raise WikidictExpansionError("expansion_catalog_invalid", "catalog needs at least one candidate")
    base_languages = set(base["languages"])
    candidates = []
    seen = set()
    for index, raw in enumerate(root["candidates"]):
        label = "candidates[%d]" % index
        item = _closed(
            raw,
            (
                "language",
                "source",
                "rights",
                "freshness",
                "budgets",
                "repositories",
                "artifacts",
                "directions",
                "notes",
            ),
            label,
        )
        language = _language(item["language"], label + ".language")
        if language in base_languages or language in seen:
            raise WikidictExpansionError("expansion_catalog_invalid", "candidate languages must be new and unique")
        seen.add(language)
        source = _closed(
            item["source"],
            ("status", "source_id", "repository_url", "exact_revision_pinned"),
            label + ".source",
        )
        if source["status"] not in _SOURCE_STATES:
            raise WikidictExpansionError("expansion_catalog_invalid", "source state is unsupported")
        if source["source_id"] is not None:
            _text(source["source_id"], label + ".source.source_id")
        if source["repository_url"] is not None:
            _text(source["repository_url"], label + ".source.repository_url")
        if not isinstance(source["exact_revision_pinned"], bool):
            raise WikidictExpansionError("expansion_catalog_invalid", "source pin fact must be boolean")
        rights = _closed(
            item["rights"],
            ("status", "license_identifier", "evidence_reference"),
            label + ".rights",
        )
        if rights["status"] not in _RIGHTS_STATES:
            raise WikidictExpansionError("expansion_catalog_invalid", "rights state is unsupported")
        _text(rights["license_identifier"], label + ".rights.license_identifier")
        if rights["evidence_reference"] is not None:
            _text(rights["evidence_reference"], label + ".rights.evidence_reference")
        freshness = _closed(
            item["freshness"], ("status", "observed_at", "reason"), label + ".freshness"
        )
        if freshness["status"] not in _FRESHNESS_STATES:
            raise WikidictExpansionError("expansion_catalog_invalid", "freshness state is unsupported")
        _text(freshness["observed_at"], label + ".freshness.observed_at")
        _text(freshness["reason"], label + ".freshness.reason")
        budgets_raw = _closed(item["budgets"], _BUDGET_FIELDS, label + ".budgets")
        budgets = {
            field: _nonnegative(budgets_raw[field], label + ".budgets." + field)
            for field in _BUDGET_FIELDS
        }
        if any(budgets[field] > limits["max_" + field] for field in _BUDGET_FIELDS):
            # The catalog remains valid; the plan reports capacity_blocked.
            pass
        if not all(isinstance(item[key], list) for key in ("repositories", "artifacts", "directions", "notes")):
            raise WikidictExpansionError("expansion_catalog_invalid", "candidate record lists are invalid")
        repositories = [
            _validate_record_shape(row, _REPOSITORY_FIELDS, label + ".repositories")
            for row in item["repositories"]
        ]
        artifacts = [
            _validate_record_shape(row, _ARTIFACT_FIELDS, label + ".artifacts")
            for row in item["artifacts"]
        ]
        directions = [
            _validate_record_shape(row, _DIRECTION_FIELDS, label + ".directions")
            for row in item["directions"]
        ]
        notes = [_text(note, label + ".notes") for note in item["notes"]]
        if budgets["pair_directions"] != sum(
            row["availability_status"] == AVAILABLE for row in directions
        ):
            raise WikidictExpansionError("expansion_catalog_invalid", "pair-direction budget differs from catalog rows")
        if source["status"] == "available" and (
            not source["exact_revision_pinned"] or not repositories or not artifacts or not directions
        ):
            raise WikidictExpansionError("expansion_catalog_invalid", "available source needs pinned registry rows")
        candidates.append(
            {
                **item,
                "language": language,
                "source": source,
                "rights": rights,
                "freshness": freshness,
                "budgets": budgets,
                "repositories": repositories,
                "artifacts": artifacts,
                "directions": directions,
                "notes": notes,
            }
        )
    return {
        **root,
        "limits": limits,
        "candidates": candidates,
    }


def _route_state(candidate: Mapping[str, Any], limits: Mapping[str, int], free_bytes: Optional[int]) -> str:
    source = candidate["source"]["status"]
    rights = candidate["rights"]["status"]
    freshness = candidate["freshness"]["status"]
    budgets = candidate["budgets"]
    if source == "unsupported":
        return "unsupported_source"
    if source == "missing_target":
        return "missing_target_repository"
    if rights == "restricted":
        return "rights_restricted"
    if rights != "exact_pinned" or candidate["rights"]["license_identifier"] != "CC0-1.0":
        return "rights_unverified"
    if any(budgets[field] > limits["max_" + field] for field in _BUDGET_FIELDS):
        return "capacity_blocked"
    if free_bytes is not None and budgets["backup_bytes"] + limits["minimum_reserve_bytes"] > free_bytes:
        return "capacity_blocked"
    if source == "partial":
        return "partial_source"
    if freshness == "historical_stale":
        return "stale_source"
    if freshness == "unknown":
        return "freshness_unknown"
    return "ready_for_fetch"


def _tasks(route_state: str) -> List[Dict[str, Any]]:
    materializable = route_state in {
        "ready_for_fetch",
        "partial_source",
        "stale_source",
        "freshness_unknown",
    }
    block = None if materializable else route_state
    return [
        {"stage": "plan", "status": "complete", "entry_point": "ExpansionPlanner.plan", "blocked_by": None},
        {"stage": "fetch", "status": "ready" if materializable else "blocked", "entry_point": "WikidictAcquisitionManager.acquire_catalog_from_managed_cache", "blocked_by": block},
        {"stage": "import", "status": "pending" if materializable else "blocked", "entry_point": "WikidictLegacyImporter.import_job", "blocked_by": "verified_acquisition" if materializable else block},
        {"stage": "seal", "status": "pending" if materializable else "blocked", "entry_point": "WikidictSliceProjector.seal", "blocked_by": "measured_acceptance_oracle" if materializable else block},
        {"stage": "query", "status": "pending" if materializable else "blocked", "entry_point": "LegacyQueryIndexBuilder.build", "blocked_by": "sealed_slice_receipt" if materializable else block},
        {"stage": "diff", "status": "pending" if materializable else "blocked", "entry_point": "SnapshotLineageStore.diff", "blocked_by": "verified_query_receipt" if materializable else block},
        {"stage": "backup", "status": "pending" if materializable else "blocked", "entry_point": "FullDataBackupManager.create", "blocked_by": "query_and_diff_receipts" if materializable else block},
        {"stage": "promotion", "status": "prohibited", "entry_point": "SnapshotLineageStore.activate", "blocked_by": "separate_backup_restore_and_activation_review"},
    ]


class ExpansionPlanner:
    """Generate and persist non-promoting catalog-derived rollout plans."""

    def __init__(
        self,
        base_registry: Mapping[str, Any],
        catalog: Mapping[str, Any],
        *,
        state_root: Optional[Union[str, Path]] = None,
    ) -> None:
        self.base = validate_slice_registry(base_registry)
        self.catalog = validate_expansion_catalog(catalog, self.base)
        self.catalog_sha256 = _sha(self.catalog)
        self.base_sha256 = _sha(self.base)
        self.state_root = None
        if state_root is not None:
            root = Path(os.path.abspath(os.fspath(Path(state_root).expanduser())))
            if root.is_symlink() or not root.is_dir():
                raise WikidictExpansionError("state_root_unsafe", "expansion state root must be a real directory")
            self.state_root = root

    def plan(
        self,
        languages: Optional[Sequence[str]] = None,
        *,
        free_bytes: Optional[int] = None,
    ) -> Dict[str, Any]:
        if free_bytes is not None:
            _nonnegative(free_bytes, "free_bytes")
        requested = (
            [candidate["language"] for candidate in self.catalog["candidates"]]
            if languages is None
            else [_language(item, "languages") for item in languages]
        )
        if len(set(requested)) != len(requested):
            raise WikidictExpansionError("expansion_request_invalid", "requested languages must be unique")
        by_language = {item["language"]: item for item in self.catalog["candidates"]}
        routes = []
        totals = {field: 0 for field in _BUDGET_FIELDS}
        for language in requested:
            candidate = by_language.get(language)
            if candidate is None:
                route = {
                    "language": language,
                    "route_state": "unsupported_language",
                    "registry_materialization_allowed": False,
                    "source": None,
                    "rights": None,
                    "freshness": None,
                    "budgets": None,
                    "tasks": _tasks("unsupported_source"),
                }
            else:
                state = _route_state(candidate, self.catalog["limits"], free_bytes)
                allowed = state in {
                    "ready_for_fetch",
                    "partial_source",
                    "stale_source",
                    "freshness_unknown",
                }
                route = {
                    "language": language,
                    "route_state": state,
                    "registry_materialization_allowed": allowed,
                    "source": candidate["source"],
                    "rights": candidate["rights"],
                    "freshness": candidate["freshness"],
                    "budgets": candidate["budgets"],
                    "tasks": _tasks(state),
                }
                for field in _BUDGET_FIELDS:
                    totals[field] += int(candidate["budgets"][field])
            routes.append(route)
        basis = {
            "schema": EXPANSION_PLAN_SCHEMA,
            "catalog_id": self.catalog["catalog_id"],
            "catalog_sha256": self.catalog_sha256,
            "base_registry_sha256": self.base_sha256,
            "selected_languages": requested,
            "routes": routes,
            "budget_totals": totals,
            "limits": self.catalog["limits"],
            "capacity_observation": {"free_bytes": free_bytes, "measured": free_bytes is not None},
            "created_at": utc_now(),
            "catalog_only": True,
            "english_pivot_required": False,
            "activation_performed": False,
            "production_current_claimed": False,
            "measured_acceptance_oracle_required": True,
        }
        receipt = {**basis, "receipt_sha256": _sha(basis)}
        if self.state_root is not None:
            path = self.state_root / "receipts" / "diff" / (
                "expansion-" + receipt["receipt_sha256"] + ".json"
            )
            path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            raw = (canonical_json(receipt) + "\n").encode("utf-8")
            flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
            descriptor = os.open(str(path), flags, 0o600)
            try:
                os.write(descriptor, raw)
                os.fsync(descriptor)
            finally:
                os.close(descriptor)
        return receipt

    def materialize_registry(
        self,
        plan_receipt: Mapping[str, Any],
        measured_acceptance_oracle: Mapping[str, Any],
    ) -> Dict[str, Any]:
        plan = dict(plan_receipt)
        if (
            plan.get("schema") != EXPANSION_PLAN_SCHEMA
            or plan.get("receipt_sha256") != _receipt_sha(plan)
            or plan.get("catalog_sha256") != self.catalog_sha256
            or plan.get("base_registry_sha256") != self.base_sha256
            or plan.get("catalog_only") is not True
            or plan.get("activation_performed") is not False
        ):
            raise WikidictExpansionError("expansion_plan_invalid", "expansion plan does not verify")
        selected = []
        by_language = {item["language"]: item for item in self.catalog["candidates"]}
        for route in plan["routes"]:
            if route.get("registry_materialization_allowed") is not True:
                raise WikidictExpansionError(
                    "expansion_route_blocked",
                    "all selected routes must clear source, rights, and capacity gates",
                )
            candidate = by_language.get(route["language"])
            if candidate is None:
                raise WikidictExpansionError("expansion_route_blocked", "route is not catalog-backed")
            selected.append(candidate)
        repositories = {item["repository_id"]: item for item in self.base["repositories"]}
        artifacts = {item["artifact_id"]: item for item in self.base["artifacts"]}
        directions: Dict[Tuple[str, str], Dict[str, Any]] = {
            (item["source_language"], item["target_language"]): item
            for item in self.base["directions"]
        }
        for candidate in selected:
            for row in candidate["repositories"]:
                key = row["repository_id"]
                if key in repositories and repositories[key] != row:
                    raise WikidictExpansionError("expansion_registry_conflict", "repository identity conflicts")
                repositories[key] = row
            for row in candidate["artifacts"]:
                key = row["artifact_id"]
                if key in artifacts and artifacts[key] != row:
                    raise WikidictExpansionError("expansion_registry_conflict", "artifact identity conflicts")
                artifacts[key] = row
            for row in candidate["directions"]:
                key = (row["source_language"], row["target_language"])
                if key in directions and directions[key] != row:
                    raise WikidictExpansionError("expansion_registry_conflict", "direction identity conflicts")
                directions[key] = row
        languages = list(self.base["languages"]) + [item["language"] for item in selected]
        registry = {
            **self.base,
            "registry_id": self.base["registry_id"] + ":expansion:" + self.catalog_sha256[:16],
            "registry_version": self.base["registry_version"] + "+expansion." + self.catalog["version"],
            "source_registry": {
                "schema_version": EXPANSION_CATALOG_SCHEMA,
                "catalog_id": self.catalog["catalog_id"],
                "catalog_version": self.catalog["version"],
                "catalog_sha256": self.catalog_sha256,
                "observed_at": self.catalog["observed_at"],
                "license_identifier": "CC0-1.0",
                "truth_boundary": TRUTH_BOUNDARY,
                "coverage_truth": COVERAGE_TRUTH,
                "staleness": {
                    "base": self.base["source_registry"]["staleness"],
                    "expansion": {
                        item["language"]: item["freshness"] for item in selected
                    },
                },
            },
            "languages": languages,
            "repositories": list(repositories.values()),
            "artifacts": list(artifacts.values()),
            "directions": list(directions.values()),
            "acceptance_oracle": json.loads(canonical_json(measured_acceptance_oracle)),
            "limitations": list(self.base["limitations"])
            + [
                "expansion languages are admitted only through the pinned expansion catalog",
                "expansion registry counts are measured after import and never budget estimates",
            ],
        }
        normalized = validate_slice_registry(registry)
        basis = {
            "schema": EXPANSION_MATERIALIZATION_SCHEMA,
            "plan_receipt_sha256": plan["receipt_sha256"],
            "catalog_sha256": self.catalog_sha256,
            "base_registry_sha256": self.base_sha256,
            "registry_sha256": _sha(normalized),
            "languages": normalized["languages"],
            "measured_acceptance_oracle": True,
            "activation_performed": False,
            "production_current_claimed": False,
        }
        return {
            "registry": normalized,
            "receipt": {**basis, "receipt_sha256": _sha(basis)},
        }


__all__ = [
    "EXPANSION_CATALOG_SCHEMA",
    "ExpansionPlanner",
    "WikidictExpansionError",
    "validate_expansion_catalog",
]
