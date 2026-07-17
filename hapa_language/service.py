"""Shared application core for the first Hapa Language read surface.

The service owns content loading and truth-labelled operation results.  HTTP and
future CLI/UI adapters call this object rather than reading committed fixtures
directly.  Returned values are defensive copies so one request cannot mutate the
process-wide content snapshot observed by another request.
"""

from __future__ import annotations

import copy
import fcntl
import json
import math
import os
import re
import sqlite3
import tempfile
import threading
import unicodedata
import uuid
from contextlib import contextmanager, nullcontext
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, Iterator, List, Mapping, Optional, Tuple, Union

from . import __version__
from .artifacts import ArtifactStore
from .backup import BackupError, BackupManager
from .card_plane import (
    CardPlaneError,
    build_export_package,
    validate_export_package,
)
from .corpus import CorpusStore
from .card_plane_outbox import CardPlaneOutbox, CardPlaneOutboxError
from .constants import CONTRACT_VERSION, NODE_ID, ORIGIN_NAMESPACE, asset_root
from .contracts import ContractError
from .domain import (
    MASTERY_DIMENSIONS,
    TRAJECTORY_STAGES,
    apply_credit_events,
    LESSON_DIMENSIONS,
    LESSON_STAGE_IDS,
    advance_lesson_state,
    build_lesson_plan,
    completion_summary,
    derive_aggregate_evidence,
    initial_dimension_state,
    normalize_lesson_observation,
    project_learning_trajectory,
    propose_lesson_revision,
    revise_transfer_hypothesis,
    review_lesson_revision,
    select_lesson_version,
    validate_card_manifest,
    validate_claim,
    validate_meaning_graph,
    validate_learner_event,
    validate_transfer_hypothesis,
)
from .domain.trajectories import TRANSFER_HYPOTHESIS_SCHEMA, TRANSFER_TRUTH_STATUS
from .domain.recommendations import (
    RecommendationError,
    digest as recommendation_digest,
    policy as recommendation_policy_projection,
    recommend as project_recommendations,
    validate_recommendation_catalog,
)
from .domain.governance import (
    append_review_action,
    build_curated_view,
    make_review_target,
    open_review_case,
    project_review_case,
    validate_review_case,
)
from .domain.learning import (
    CORE_MASTERY_DIMENSIONS,
    CREDIT_ELIGIBLE_ATTESTATION_SOURCES,
    LEARNER_EVENT_SCHEMA,
    TRAJECTORY_STAGE_ORDER,
)
from .events import (
    GENESIS_DIGEST,
    IdentitySidecar,
    IdentitySidecarError,
    canonical_json,
    create_event,
    sha256_hex,
    utc_now,
)
from .domain.conflicts import (
    CONFLICT_PROJECTION_SCHEMA,
    create_lineage_action,
    create_lineage_receipt,
    project_artifact_conflicts,
    validate_artifact_ref,
)
from .interchange import build_jsonld_bundle, import_jsonld_bundle
from .mutation_lock import CrossProcessMutationLock, MutationLockError
from .peer_snapshots import (
    COMMAND_SCHEMA as PEER_SNAPSHOT_COMMAND_SCHEMA,
    PeerSnapshotConflict,
    PeerSnapshotError,
    PeerSnapshotStore,
)
from .recovery import (
    RecoveryCenter,
    RecoveryError,
    build_recovery_command,
    recovery_error_payload,
    unknown_recovery_context,
)
from .storage import Storage, StorageError, scan_public_payload
from .sync import PeerSyncError, build_artifact_lineage_event
from .sync_runtime import AUTO_ADAPTER, PeerSyncRuntime, SyncRuntimeError


PUBLIC_HEALTH: Mapping[str, Any] = {
    "ok": True,
    "node_id": NODE_ID,
    "status": "ok",
    "version": __version__,
}

IDEMPOTENCY_PATTERN = re.compile(r"^[A-Za-z0-9._:-]{1,128}$")
LESSON_ID_PATTERN = re.compile(r"^[A-Za-z0-9._:-]{1,160}$")
TRANSFER_CHAIN_SCHEMA = "hapa.language.transfer-hypothesis-chain.v1"
TRANSFER_CHAIN_OBJECT_TYPE = "transfer_hypothesis_chain"
LEARNING_AGGREGATE_SCHEMA = "hapa.language.lesson-effectiveness-aggregate.v1"
LEARNING_CONSENT_SCHEMA = "hapa.language.aggregate-research-consent.v1"
LESSON_REVISION_SCHEMA = "hapa.language.lesson-revision.v1"
LEARNING_AGGREGATE_OBJECT_TYPE = "lesson_effectiveness_aggregate"
LEARNING_AGGREGATE_CONTROL_OBJECT_TYPE = "lesson_effectiveness_aggregate_control"
LEARNING_CONSENT_OBJECT_TYPE = "aggregate_research_consent"
LEARNING_WITHDRAWAL_OBJECT_TYPE = "aggregate_research_withdrawal"
LESSON_REVISION_OBJECT_TYPE = "lesson_revision"
LEARNING_AGGREGATE_FEED = "hapa.language.aggregate-research.local"
LEARNING_MINIMUM_COHORT = 5
LINEAGE_ACTION_COMMAND_SCHEMA = "hapa.language.lineage-action-command.v1"
LINEAGE_WORKBENCH_SCHEMA = "hapa.language.lineage-workbench.v1"
LINEAGE_ACTION_LIST_SCHEMA = "hapa.language.lineage-action-list.v1"
LINEAGE_CONFLICT_DETAIL_SCHEMA = "hapa.language.lineage-conflict-detail.v1"
LINEAGE_TRUST_REGISTRY_SCHEMA = "hapa.language.lineage-trust-registry.v1"
LINEAGE_ACTION_OBJECT_TYPE = "artifact_lineage_action"
LINEAGE_TRUST_OBJECT_TYPE = "artifact_lineage_trust"
LINEAGE_FEED_PREFIX = "hapa.language.artifact-lineage."
LINEAGE_ACTION_COMMANDS = frozenset(
    {"fork", "cite", "compatible_merge", "supersede", "retract"}
)
LINEAGE_TRUST_STATES = frozenset({"trusted", "blocked"})
LINEAGE_KEY_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9:._-]{0,255}$")
LINEAGE_ARTIFACT_ID_PATTERN = re.compile(
    r"^[A-Za-z0-9][A-Za-z0-9:._/-]{0,1023}$"
)
LINEAGE_REASON_PATTERN = re.compile(
    r"^[a-z][a-z0-9]*(?:[._-][a-z0-9]+)*$"
)
GOVERNANCE_SCOPE_LIST_FIELDS = (
    "languages",
    "regions",
    "communities",
    "age_groups",
    "registers",
    "interaction_contexts",
    "media",
)
GOVERNANCE_REVIEW_DOMAINS = frozenset(
    {"linguistic_cultural", "pedagogical_effectiveness", "rights_provenance"}
)
GOVERNANCE_ATTESTATION_DOMAIN = "linguistic_cultural"
GOVERNANCE_TEACHING_ACCEPTANCE_DOMAIN = "linguistic_cultural"
GOVERNANCE_EVENT_STATE_SCHEMA = "hapa.language.review-case-event-state.v1"
GOVERNANCE_CONFLICT_CODES = frozenset(
    {
        "idempotency_conflict",
        "stale_review_case",
        "terminal_review_case",
        "origin_action_forbidden",
        "retraction_actor",
        "resolver_conflict",
        "unknown_resolution",
        "resolution_scope",
        "contribution_promotion_forbidden",
        "uncommitted_claim",
        "settler_history_conflict",
        "unresolved_review_decision",
        "review_domain_action_mismatch",
    }
)
LEARNER_EVENT_FIELDS = (
    "schema_version",
    "event_id",
    "learner_id",
    "card_id",
    "lesson_id",
    "lesson_version",
    "stage",
    "observed_at",
    "attempt",
    "feedback",
    "mastery",
    "private_evidence",
    "consent",
    "retention",
    "privacy_class",
    "export_class",
    "extensions",
)

CARD_PLANE_DELIVERY_ELIGIBILITY_SCHEMA = (
    "hapa.language.overwind-card-delivery-eligibility.v1"
)

ROUTE_INVENTORY = (
    ("GET", "/health", "public", False, "available"),
    ("POST", "/session/bootstrap", "local_ui_bootstrap", True, "available"),
    ("GET", "/capabilities", "protected", False, "available"),
    ("GET", "/v1/routes", "protected", False, "available"),
    ("GET", "/v1/status", "protected", False, "available"),
    ("GET", "/v1/readiness", "protected", False, "available"),
    ("GET", "/v1/cards", "protected", False, "available"),
    ("GET", "/v1/cards/{card}", "protected", False, "available"),
    ("GET", "/v1/card-plane/status", "protected", False, "available"),
    (
        "GET",
        "/v1/card-plane/delivery-eligibility",
        "protected",
        False,
        "available",
    ),
    ("GET", "/v1/card-plane/export", "protected", False, "available"),
    ("POST", "/v1/card-plane/stage", "protected", True, "available"),
    ("POST", "/v1/card-plane/acknowledge", "protected", True, "available"),
    ("GET", "/v1/sources", "protected", False, "available"),
    ("GET", "/v1/graph/{card}", "protected", False, "available"),
    ("GET", "/v1/profile", "protected", False, "available"),
    ("POST", "/v1/profile/onboarding", "protected", True, "available"),
    ("POST", "/v1/profile/consent", "protected", True, "available"),
    ("GET", "/v1/progress", "protected", False, "available"),
    ("GET", "/v1/lessons/{lesson}", "protected", False, "available"),
    ("POST", "/v1/lessons/start", "protected", True, "available"),
    ("POST", "/v1/lessons/step", "protected", True, "available"),
    ("POST", "/v1/lessons/complete", "protected", True, "available"),
    ("POST", "/v1/practice", "protected", True, "available"),
    ("GET", "/v1/learning-intelligence", "protected", False, "available"),
    ("POST", "/v1/learning-intelligence/consent", "protected", True, "available"),
    ("POST", "/v1/learning-intelligence/aggregates/derive", "protected", True, "available"),
    ("POST", "/v1/learning-intelligence/aggregates/withdraw", "protected", True, "available"),
    ("POST", "/v1/learning-intelligence/lesson-revisions/propose", "protected", True, "available"),
    ("POST", "/v1/learning-intelligence/lesson-revisions/review", "protected", True, "available"),
    ("POST", "/v1/learning-intelligence/lesson-selection", "protected", False, "available"),
    ("GET", "/v1/recommendations/policy", "protected", False, "available"),
    ("POST", "/v1/recommendations/preview", "protected", False, "available"),
    ("POST", "/v1/trajectories/project", "protected", False, "available"),
    ("POST", "/v1/trajectories/hypotheses/propose", "protected", True, "available"),
    ("POST", "/v1/trajectories/hypotheses/revise", "protected", True, "available"),
    ("GET", "/v1/reviews", "protected", False, "available"),
    ("GET", "/v1/contributions", "protected", False, "available"),
    ("POST", "/v1/contributions/propose", "protected", True, "available"),
    ("POST", "/v1/contributions/review", "protected", True, "available"),
    ("GET", "/v1/governance/review-cases", "protected", False, "available"),
    ("POST", "/v1/governance/review-cases/open", "protected", True, "available"),
    ("POST", "/v1/governance/review-cases/actions", "protected", True, "available"),
    ("POST", "/v1/governance/curated-views/project", "protected", False, "available"),
    ("GET", "/v1/events/verify", "protected", False, "available"),
    ("GET", "/v1/interchange/export", "protected", False, "available"),
    ("POST", "/v1/interchange/import/verify", "protected", False, "available"),
    ("GET", "/v1/sync/status", "protected", False, "available"),
    ("GET", "/v1/sync/doctor", "protected", False, "available"),
    ("POST", "/v1/sync/init", "protected", True, "runtime"),
    ("POST", "/v1/sync/catalog", "protected", False, "runtime"),
    ("POST", "/v1/sync/select", "protected", True, "runtime"),
    ("POST", "/v1/sync/append", "protected", True, "runtime"),
    ("POST", "/v1/sync/verify", "protected", False, "runtime"),
    ("POST", "/v1/sync/inspect", "protected", False, "runtime"),
    ("POST", "/v1/sync/push", "protected", True, "runtime"),
    ("POST", "/v1/sync/pull", "protected", True, "runtime"),
    ("GET", "/v1/sync/recovery", "protected", False, "available"),
    ("GET", "/v1/sync/snapshots", "protected", False, "available"),
    ("GET", "/v1/sync/snapshots/{digest}", "protected", False, "available"),
    ("POST", "/v1/sync/snapshots/verify", "protected", True, "available"),
    ("POST", "/v1/sync/materialize", "protected", True, "available"),
    ("POST", "/v1/sync/recovery/retry", "protected", True, "available"),
    ("POST", "/v1/sync/recovery/rebase", "protected", True, "available"),
    ("POST", "/v1/sync/recovery/discard", "protected", True, "available"),
    ("GET", "/v1/lineage/conflicts", "protected", False, "available"),
    ("GET", "/v1/lineage/conflicts/{artifact_id}", "protected", False, "available"),
    ("GET", "/v1/lineage/actions", "protected", False, "available"),
    ("POST", "/v1/lineage/actions", "protected", True, "available"),
    ("POST", "/v1/lineage/publish", "protected", True, "available"),
    ("GET", "/v1/lineage/trust", "protected", False, "available"),
    ("POST", "/v1/lineage/trust", "protected", True, "available"),
    ("GET", "/v1/backup/status", "protected", False, "available"),
    ("POST", "/v1/backup/create", "protected", True, "available"),
    ("POST", "/v1/backup/verify", "protected", False, "available"),
    ("POST", "/v1/backup/restore", "protected", False, "available_dry_run_only"),
    ("GET", "/v1/data-foundation/status", "protected", False, "available"),
    ("GET", "/v1/data-foundation/hybrid-projection", "protected", False, "available"),
    ("GET", "/v1/data-foundation/capacity-reservations", "protected", False, "available"),
    ("GET", "/v1/data-foundation/current-refresh", "protected", False, "available"),
    ("GET", "/v1/data-foundation/wiktionary-acquisition", "protected", False, "available"),
    ("GET", "/v1/data-foundation/source-locks", "protected", False, "available"),
    ("GET", "/v1/data-foundation/current-refresh/jobs", "protected", False, "available"),
    ("GET", "/v1/data-foundation/current-refresh/jobs/{job_id}", "protected", False, "available"),
    ("POST", "/v1/data-foundation/current-refresh/jobs", "protected", True, "available"),
    ("POST", "/v1/data-foundation/current-refresh/jobs/{job_id}/actions", "protected", True, "available"),
    ("GET", "/v1/data-foundation/wiktionary-acquisition/jobs", "protected", False, "available"),
    ("GET", "/v1/data-foundation/wiktionary-acquisition/jobs/{job_id}", "protected", False, "available"),
    ("POST", "/v1/data-foundation/wiktionary-acquisition/jobs", "protected", True, "available"),
    ("POST", "/v1/data-foundation/wiktionary-acquisition/jobs/{job_id}/actions", "protected", True, "available"),
    ("GET", "/v1/data-foundation/catalog", "protected", False, "available"),
    ("GET", "/v1/data-foundation/jobs", "protected", False, "available"),
    ("GET", "/v1/lexicon/search", "protected", False, "available"),
    ("GET", "/v1/opportunities", "protected", False, "available"),
    ("GET", "/v1/opportunities/{id}", "protected", False, "available"),
    ("POST", "/v1/opportunities/discover", "protected", True, "available"),
    ("POST", "/v1/opportunities/rank", "protected", False, "available"),
    ("POST", "/v1/opportunities/{id}/triage", "protected", True, "available"),
    ("POST", "/v1/opportunities/{id}/mark", "protected", True, "available"),
    ("POST", "/v1/opportunities/{id}/draft", "protected", True, "available"),
    ("POST", "/v1/full-data-backup/create", "protected", True, "available"),
    ("POST", "/v1/full-data-backup/verify", "protected", False, "available"),
    ("GET", "/v1/server/status", "protected", False, "available"),
    ("POST", "/v1/server/bootstrap", "protected", False, "available"),
    ("POST", "/v1/server/stop", "protected", False, "available"),
)

RECOVERY_ROUTE_PATHS = frozenset(
    path for _method, path, _auth, _mutation, _status in ROUTE_INVENTORY
    if path == "/v1/sync/recovery"
    or path == "/v1/sync/snapshots"
    or path.startswith("/v1/sync/recovery/")
    or path.startswith("/v1/sync/snapshots/")
    or path == "/v1/sync/materialize"
)


class ServiceError(RuntimeError):
    """A stable application error safe to expose through an adapter."""

    def __init__(self, code: str, message: str, status: int = 500) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.status = status

    def as_dict(self) -> Dict[str, Any]:
        return {"code": self.code, "message": self.message, "status": self.status}


class RecoveryServiceError(ServiceError):
    """HTTP/CLI-safe recovery error retaining the closed minimized payload."""

    def __init__(self, payload: Mapping[str, Any], status: int) -> None:
        error = payload.get("error", {})
        super().__init__(
            str(error.get("code", "recovery_internal_error")),
            str(error.get("message", "Recovery request failed without an external effect.")),
            status,
        )
        self.payload = copy.deepcopy(dict(payload))


class _PlanningSigner:
    """Non-production signer used only inside an isolated dry-run ledger."""

    key_id = "dry-run:ephemeral-planning-key"

    def identity(self) -> Dict[str, Any]:
        return {"key_id": self.key_id}

    def sign(self, message: bytes) -> str:
        return "dry-run-signature:" + sha256_hex(message.decode("ascii"))

    def verify(
        self, message: bytes, signature: str, *, key_id: Optional[str] = None
    ) -> bool:
        return (
            (key_id is None or key_id == self.key_id)
            and signature == self.sign(message)
        )


def _reject_duplicate_keys(pairs: List[Tuple[str, Any]]) -> Dict[str, Any]:
    result: Dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate JSON object key")
        result[key] = value
    return result


def _reject_nonfinite(_value: str) -> None:
    raise ValueError("non-finite JSON number")


def _read_json(path: Path) -> Dict[str, Any]:
    try:
        raw = path.read_text(encoding="utf-8")
        value = json.loads(
            raw,
            object_pairs_hook=_reject_duplicate_keys,
            parse_constant=_reject_nonfinite,
        )
    except (OSError, UnicodeError, ValueError, json.JSONDecodeError) as exc:
        raise ServiceError(
            "content_unavailable", "required application content is unavailable", 503
        ) from exc
    if not isinstance(value, dict):
        raise ServiceError(
            "invalid_content", "required application content is invalid", 503
        )
    return value


class HapaLanguageService:
    """Load one immutable candidate-content snapshot and expose core reads."""

    def __init__(
        self,
        *,
        data_root: Optional[Union[str, Path]] = None,
        state_root: Optional[Union[str, Path]] = None,
        storage: Optional[Storage] = None,
        sync_runtime: Any = AUTO_ADAPTER,
        identity_signer: Optional[Any] = None,
    ) -> None:
        self.data_root = Path(data_root or asset_root("data")).expanduser().resolve()
        if not self.data_root.is_dir() or self.data_root.is_symlink():
            raise ServiceError("content_unavailable", "content directory is unavailable", 503)

        if storage is None:
            if state_root is None:
                from .constants import state_root as default_state_root

                resolved_state_root = default_state_root()
            else:
                resolved_state_root = Path(
                    os.path.abspath(os.fspath(Path(state_root).expanduser()))
                )
            self.storage = Storage(resolved_state_root)
        else:
            self.storage = storage
        self.state_root = self.storage.state_root
        self.artifact_store = ArtifactStore(self.state_root)
        self.corpus_store = CorpusStore(self.state_root)
        self._identity_signer = identity_signer or IdentitySidecar(self.state_root)
        self.backup_manager = BackupManager(self.storage)
        self.peer_snapshot_store = PeerSnapshotStore(self.state_root)
        self.recovery_center = RecoveryCenter(self.peer_snapshot_store)
        if sync_runtime is AUTO_ADAPTER:
            self.sync_runtime = PeerSyncRuntime(
                self.state_root, storage=self.storage
            )
        elif sync_runtime is None:
            self.sync_runtime = PeerSyncRuntime(
                self.state_root, storage=self.storage, adapter=None
            )
        else:
            self.sync_runtime = sync_runtime

        self._index: Dict[str, Any] = {}
        self._cards: Dict[str, Dict[str, Any]] = {}
        self._graphs: Dict[str, Dict[str, Any]] = {}
        self._claims: Dict[str, Dict[str, Any]] = {}
        self._sources: Dict[str, Dict[str, Any]] = {}
        self._source_registry: Dict[str, Any] = {}
        self._summaries: List[Dict[str, Any]] = []
        self._aliases: Dict[str, str] = {}
        self._recommendation_profiles: Dict[str, Dict[str, Any]] = {}
        self._recommendation_catalog: Dict[str, Any] = {}
        self._recommendation_catalog_digest = ""
        self._mutation_lock = threading.RLock()
        self._process_mutation_lock_path = self.state_root / ".mutation.lock"
        self._current_refresh_job_lock = threading.RLock()
        self._current_refresh_job_manager: Optional[Any] = None
        self._wiktionary_acquisition_job_lock = threading.RLock()
        self._wiktionary_acquisition_job_manager: Optional[Any] = None
        self._load_content()

    @staticmethod
    def health() -> Dict[str, Any]:
        """Return the deliberately constant, non-diagnostic public response."""

        return dict(PUBLIC_HEALTH)

    def _safe_content_path(self, relative: str) -> Path:
        if not isinstance(relative, str) or not relative or Path(relative).is_absolute():
            raise ServiceError("invalid_content", "content index path is invalid", 503)
        candidate = (self.data_root / relative).resolve()
        try:
            candidate.relative_to(self.data_root)
        except ValueError as exc:
            raise ServiceError("invalid_content", "content index path is invalid", 503) from exc
        if candidate.is_symlink() or not candidate.is_file():
            raise ServiceError("content_unavailable", "indexed content is unavailable", 503)
        return candidate

    def _load_content(self) -> None:
        index = _read_json(self._safe_content_path("index.json"))
        entries = index.get("cards")
        if not isinstance(entries, list) or not entries:
            raise ServiceError("invalid_content", "content index has no Cards", 503)

        registry = _read_json(self._safe_content_path("source-registry.json"))
        raw_sources = registry.get("sources")
        if not isinstance(raw_sources, list):
            raise ServiceError("invalid_content", "source registry is invalid", 503)
        sources: Dict[str, Dict[str, Any]] = {}
        for source in raw_sources:
            if not isinstance(source, dict):
                raise ServiceError("invalid_content", "source registry is invalid", 503)
            identity = source.get("identity")
            source_id = identity.get("global_id") if isinstance(identity, dict) else None
            if not isinstance(source_id, str) or not source_id or source_id in sources:
                raise ServiceError("invalid_content", "source registry identity is invalid", 503)
            sources[source_id] = copy.deepcopy(source)

        cards: Dict[str, Dict[str, Any]] = {}
        graphs: Dict[str, Dict[str, Any]] = {}
        claims: Dict[str, Dict[str, Any]] = {}
        summaries: List[Dict[str, Any]] = []
        aliases: Dict[str, str] = {}

        for raw_entry in entries:
            if not isinstance(raw_entry, dict):
                raise ServiceError("invalid_content", "content index entry is invalid", 503)
            code = raw_entry.get("candidate_code")
            relative = raw_entry.get("path")
            if not isinstance(code, str) or not code or not isinstance(relative, str):
                raise ServiceError("invalid_content", "content index entry is invalid", 503)
            canonical_code = code.upper()
            if canonical_code in cards:
                raise ServiceError("invalid_content", "content index repeats a Card", 503)

            try:
                card = validate_card_manifest(_read_json(self._safe_content_path(relative)))
                graph = validate_meaning_graph(
                    _read_json(self._safe_content_path("graph/%s.json" % code.lower()))
                )
                raw_claim_set = _read_json(
                    self._safe_content_path("claims/%s.json" % code.lower())
                )
                raw_claims = raw_claim_set.get("claims")
                if not isinstance(raw_claims, list) or not raw_claims:
                    raise ValueError("claim set has no claims")
                normalized_claims = [
                    validate_claim(value) for value in raw_claims
                ]
            except ServiceError:
                raise
            except Exception as exc:
                raise ServiceError(
                    "invalid_content", "candidate Card content is invalid", 503
                ) from exc

            card_identity = card.get("identity", {})
            global_id = card_identity.get("global_id")
            native_id = card_identity.get("native_id")
            if global_id != raw_entry.get("card_id"):
                raise ServiceError("invalid_content", "Card index identity mismatch", 503)

            graph_ids = {
                item.get("identity", {}).get("global_id")
                for item in graph.get("objects", [])
                if isinstance(item, dict) and isinstance(item.get("identity"), dict)
            }
            claim_ids = {
                item.get("identity", {}).get("global_id") for item in normalized_claims
            }
            refs = card.get("graph_refs", {})
            if not set(refs.get("claim", [])).issubset(claim_ids):
                raise ServiceError("invalid_content", "Card claim reference is unresolved", 503)
            referenced_graph = set()
            for key in ("construal", "construction", "contrast", "focal", "form", "frame", "residual"):
                referenced_graph.update(refs.get(key, []))
            if not referenced_graph.issubset(graph_ids):
                raise ServiceError("invalid_content", "Card graph reference is unresolved", 503)
            if not set(refs.get("source", [])).issubset(sources):
                raise ServiceError("invalid_content", "Card source reference is unresolved", 503)

            cards[canonical_code] = card
            graphs[canonical_code] = graph
            claims[canonical_code] = {
                "card_code": canonical_code,
                "claims": normalized_claims,
                "schema_version": raw_claim_set.get("schema_version"),
            }
            summary = copy.deepcopy(raw_entry)
            summary.update(
                {
                    "availability": copy.deepcopy(card.get("availability", {})),
                    "card_type": card.get("card_type"),
                    "truth_facets": copy.deepcopy(card.get("validation_facets", [])),
                    "version": card_identity.get("version"),
                }
            )
            summaries.append(summary)
            for alias in (canonical_code, canonical_code.lower(), global_id, native_id):
                if isinstance(alias, str) and alias:
                    aliases[alias] = canonical_code

        try:
            recommendation_index = _read_json(
                self._safe_content_path("recommendations/index.json")
            )
            raw_profile_entries = recommendation_index.get("profiles")
            if not isinstance(raw_profile_entries, list):
                raise RecommendationError(
                    "recommendation_content_closure_invalid",
                    "recommendation profile index is invalid",
                )
            profile_documents: Dict[str, Any] = {}
            for entry in raw_profile_entries:
                if not isinstance(entry, Mapping) or not isinstance(
                    entry.get("path"), str
                ):
                    raise RecommendationError(
                        "recommendation_content_closure_invalid",
                        "recommendation profile index entry is invalid",
                    )
                path = str(entry["path"])
                profile_documents[path] = _read_json(self._safe_content_path(path))
            recommendation_catalog = validate_recommendation_catalog(
                index=recommendation_index,
                profile_documents=profile_documents,
                cards=cards,
                claims=claims,
                sources=sources,
            )
        except RecommendationError as exc:
            raise ServiceError(
                "recommendation_content_closure_invalid",
                "deterministic recommendation content closure is invalid",
                503,
            ) from exc
        except ServiceError as exc:
            raise ServiceError(
                "recommendation_content_closure_invalid",
                "deterministic recommendation content closure is unavailable",
                503,
            ) from exc

        self._index = copy.deepcopy(index)
        self._cards = cards
        self._graphs = graphs
        self._claims = claims
        self._sources = sources
        self._source_registry = copy.deepcopy(registry)
        self._summaries = summaries
        self._aliases = aliases
        self._recommendation_profiles = recommendation_catalog["profiles"]
        self._recommendation_catalog = recommendation_catalog["catalog"]
        self._recommendation_catalog_digest = recommendation_catalog[
            "catalog_digest"
        ]

    def readiness(self) -> Dict[str, Any]:
        checks: Dict[str, Dict[str, Any]] = {
            "content": {
                "ok": bool(
                    self._cards
                    and self._graphs
                    and self._claims
                    and self._sources
                    and len(self._recommendation_profiles) == len(self._cards)
                ),
                "status": "ready" if self._cards else "unavailable",
            }
        }
        try:
            self.storage.projection_digest("private")
            self.storage.projection_digest("public")
            checks["storage"] = {"ok": True, "status": "ready"}
        except Exception:
            checks["storage"] = {"ok": False, "status": "unavailable"}
        ready = all(item["ok"] for item in checks.values())
        return {
            "ok": ready,
            "node_id": NODE_ID,
            "status": "ready" if ready else "degraded",
            "checks": checks,
        }

    def status(self) -> Dict[str, Any]:
        readiness = self.readiness()
        replication = self.sync_status()
        return {
            "ok": readiness["ok"],
            "node_id": NODE_ID,
            "status": readiness["status"],
            "content": {
                "cards": len(self._cards),
                "claims": sum(len(value["claims"]) for value in self._claims.values()),
                "graph_objects": sum(len(value.get("objects", [])) for value in self._graphs.values()),
                "sources": len(self._sources),
                "recommendation_profiles": len(self._recommendation_profiles),
                "recommendation_catalog_digest": self._recommendation_catalog_digest,
                "truth_state": "candidate_not_accepted_for_teaching",
            },
            "custody": {
                "private_learner_history": "local_non_exportable_ledger",
                "public_history": "local-unacknowledged_until_hypercore_receipt",
            },
            "replication": replication,
        }

    def capabilities(self) -> Dict[str, Any]:
        backup = self.backup_status()
        sync = self.sync_status()
        runtime_status = sync.get("runtime_status", sync.get("status", "unavailable"))
        sync_action_status = "available" if sync.get("available") is True else runtime_status
        backup_capability = {
            "auth": "protected",
            "available": backup["available"],
            "status": backup["status"],
            "contains_private_data": True,
            "protection": "plaintext-owner-selected-copy",
            "restore_mode": "verified_dry_run_only_while_service_is_live",
        }
        if backup.get("reason"):
            backup_capability["reason"] = backup["reason"]
        return {
            "ok": True,
            "node_id": NODE_ID,
            "origin_namespace": ORIGIN_NAMESPACE,
            "contract_version": CONTRACT_VERSION,
            "capabilities": {
                "health": {"auth": "public", "method": "GET", "path": "/health", "status": "available"},
                "status": {"auth": "protected", "method": "GET", "path": "/v1/status", "status": "available"},
                "readiness": {"auth": "protected", "method": "GET", "path": "/v1/readiness", "status": "available"},
                "cards": {"auth": "protected", "method": "GET", "path": "/v1/cards", "status": "available"},
                "card_plane": {
                    "auth": "protected",
                    "available": True,
                    "status": "available_offline_operator_handoff",
                    "origin_custody": NODE_ID,
                    "delivery_truth_states": [
                        "local_unacknowledged",
                        "local_stale",
                        "acknowledged",
                    ],
                    "anvil": "validation_only_no_apply_no_forge",
                    "overwind": "offline_export_and_strict_receipt_import_only",
                    "receipt_authenticity": "operator_attested_not_cryptographically_verified",
                    "live_network_or_process": False,
                    "surfaces": {
                        "api": "available",
                        "cli": "available",
                        "browser_ui": "bounded_status_stage_export_only",
                    },
                    "operations": {
                        "status": {"api": True, "cli": True, "browser_ui": True},
                        "export": {"api": True, "cli": True, "browser_ui": True},
                        "stage": {"api": True, "cli": True, "browser_ui": True},
                        "receipt_import": {
                            "api": True,
                            "cli": True,
                            "browser_ui": False,
                        },
                    },
                },
                "graph": {"auth": "protected", "status": "available"},
                "learning": {"auth": "protected", "status": "available_local_private"},
                "recommendations": {
                    "auth": "protected",
                    "available": True,
                    "status": "available_local_private",
                    "policy": "deterministic_evidence_obligation_first",
                    "factor_count": 12,
                    "as_of": "caller_supplied_canonical_utc_required",
                    "persistence": "preview_only_never_stored",
                    "surfaces": {
                        "api": "available",
                        "cli": "available",
                        "browser_ui": "available",
                    },
                },
                "transfer_trajectories": {
                    "auth": "protected",
                    "available": True,
                    "status": "available_local_private",
                    "hypotheses": "append_only_revisable",
                    "practice_scope": "same_learner_card_cross_session",
                    "known_languages": "profile_bound_plural",
                    "target_language": "card_scoped_no_pivot",
                    "raw_practice_return": "never",
                    "export_class": "never",
                    "surfaces": {
                        "api": "available",
                        "cli": "available",
                        "browser_ui": "unavailable",
                    },
                    "browser_reason": "trajectory_controls_not_implemented",
                },
                "voice_pronunciation": {
                    "auth": "protected",
                    "available": True,
                    "status": "available_browser_ui_only",
                    "surface": "browser_ui_only",
                    "host": {
                        "microphone_policy": "available_same_origin",
                        "session_blob_playback": "available",
                    },
                    "browser_runtime": {
                        "media_recorder": "unknown_until_runtime",
                        "microphone_permission": "unknown_until_runtime",
                    },
                    "consent": "explicit_per_attempt",
                    "raw_audio": {
                        "custody": "browser_page_memory_only",
                        "upload": "unavailable",
                        "storage": "unavailable",
                    },
                    "processing": {
                        "cloud": "none",
                        "transcription": "none",
                        "speech_scoring": "none",
                    },
                    "capture_api_route": "none",
                    "coded_receipt_route": "/v1/practice",
                },
                "contributions": {"auth": "protected", "status": "available_proposal_only"},
                "governance": {
                    "auth": "protected",
                    "available": True,
                    "status": "available_local_private",
                    "authority": "declared_not_verified",
                    "custody": "local_private_never_export",
                    "surfaces": {
                        "api": "available",
                        "cli": "available",
                        "browser_ui": "available",
                    },
                },
                "lineage_workbench": {
                    "auth": "protected",
                    "available": True,
                    "status": "available",
                    "actions": [
                        "fork",
                        "cite",
                        "compatible_merge",
                        "supersede",
                        "retract",
                    ],
                    "compatible_merge": "presentation_mvr_only",
                    "knowledge_merge": "set_union_no_last_write_wins",
                    "custody_states": [
                        "local_private",
                        "local_unacknowledged",
                        "acknowledged",
                    ],
                    "peer_replicas": "observations_not_local_origin_ledger",
                    "peer_observation_materialization": "phase_a_reconstruction_only",
                    "trust_basis": "exact_signing_key_only_no_cultural_authority",
                    "push_available": sync.get("available") is True,
                    "surfaces": {
                        "api": "available",
                        "cli": "available",
                        "browser_ui": "available",
                    },
                },
                "interchange": {"auth": "protected", "status": "available_verify_dry_run"},
                "publication": {
                    "auth": "protected",
                    "available": True,
                    "status": (
                        "available_local_queue_and_verified_push"
                        if sync.get("available") is True
                        else "available_local_queue_push_%s" % sync_action_status
                    ),
                    "queue": {
                        "available": True,
                        "status": "available_local_unacknowledged_intent",
                    },
                    "push": {
                        "available": sync.get("available") is True,
                        "status": sync_action_status,
                    },
                    "acknowledged": sync.get("acknowledged") is True,
                    "custody": "hypercore_receipt_then_sqlite_acknowledgement",
                },
                "peer_sync": {
                    "auth": "protected",
                    "available": sync.get("available") is True,
                    "status": sync_action_status,
                    "transport": "literal_loopback_hypercore_noise",
                    "surfaces": {
                        "api": "available",
                        "cli": "available",
                        "browser_ui": "unavailable",
                    },
                    "browser_reason": "peer_sync_controls_not_implemented",
                    "packaging_boundary": "sidecar_sources_and_lock_packaged_dependencies_external",
                    "dependency_install": "required_for_peer_sync",
                },
                "backup": backup_capability,
                "data_foundation": {
                    "auth": "protected",
                    "available": True,
                    "status": "available_local_candidate_only",
                    "languages": ["en", "it", "ja", "zh", "vi", "ko"],
                    "directed_pair_count": 30,
                    "network_input": "forbidden",
                    "caller_selected_paths": "forbidden",
                    "discovery_truth": "resource_gap_until_independent_sources_acquired",
                    "accepted_for_teaching": False,
                    "current_refresh": {
                        "status": "available_read_only",
                        "network_used": False,
                        "state_mutated": False,
                        "mutation_surfaces_exposed": False,
                    },
                    "current_refresh_jobs": {
                        "status": "available",
                        "operations": ["plan", "fetch", "build", "verify"],
                        "actions": ["cancel", "resume", "recover"],
                        "worker_model": "durable_background_lease_not_http_request",
                        "network_authority": "explicit_exact_wikimedia_https_for_fetch_only",
                        "activation_performed": False,
                    },
                    "wiktionary_acquisition": {
                        "status": "available_locked_source_custody_only",
                        "operations": ["plan", "acquire", "verify"],
                        "actions": ["cancel", "resume", "recover"],
                        "worker_model": "durable_background_lease_not_http_request",
                        "network_authority": "explicit_exact_locked_wikimedia_https_for_acquire_only",
                        "caller_urls_paths_and_mirrors": "forbidden",
                        "atomic_source_closure": "six_of_six",
                        "extraction_performed": False,
                        "queryable": False,
                        "backup_verified": False,
                        "accepted_for_teaching": False,
                    },
                    "hybrid_projection": {
                        "status": "available_read_only_shadow_receipts",
                        "canonical_store": "hapa_language_sqlite",
                        "elasticsearch": "shadow_build_and_exhaustive_verification_available_alias_activation_absent",
                        "redis": "bounded_contract_only_socket_transport_absent",
                        "overwind": "reviewed_card_events_only_live_delivery_absent",
                        "network_used_by_status": False,
                        "state_mutated_by_status": False,
                        "accepted_for_teaching": False,
                    },
                    "surfaces": {
                        "api": "available",
                        "cli": "available",
                        "browser_ui": "available",
                    },
                },
            },
            "routes": self.routes()["routes"],
        }

    def routes(self) -> Dict[str, Any]:
        backup_available = self.backup_status().get("available") is True
        sync = self.sync_status()
        sync_action_status = (
            "available"
            if sync.get("available") is True
            else sync.get("runtime_status", sync.get("status", "unavailable"))
        )
        return {
            "ok": True,
            "schema_version": "hapa.language.route-inventory.v1",
            "routes": [
                {
                    "method": method,
                    "path": path,
                    "auth": auth,
                    "mutation": mutation,
                    "status": (
                        "unavailable"
                        if path.startswith("/v1/backup/") and not backup_available
                        else status
                        if path in RECOVERY_ROUTE_PATHS
                        else sync_action_status
                        if path.startswith("/v1/sync/")
                        and path not in {"/v1/sync/status", "/v1/sync/doctor"}
                        else status
                    ),
                }
                for method, path, auth, mutation, status in ROUTE_INVENTORY
            ],
        }

    def cards(self) -> Dict[str, Any]:
        return {
            "ok": True,
            "count": len(self._summaries),
            "truth_state": "candidate_not_accepted_for_teaching",
            "cards": copy.deepcopy(self._summaries),
        }

    def list_cards(self) -> List[Dict[str, Any]]:
        """Return just the Card summaries for in-process callers."""

        return copy.deepcopy(self._summaries)

    def _card_plane_records(self) -> List[Dict[str, Any]]:
        records: List[Dict[str, Any]] = []
        for code in sorted(self._cards):
            source_ids = self._cards[code].get("graph_refs", {}).get("source", [])
            records.append(
                {
                    "candidate_code": code,
                    "card": copy.deepcopy(self._cards[code]),
                    "graph": copy.deepcopy(self._graphs[code]),
                    "claims": copy.deepcopy(self._claims[code]),
                    "sources": [
                        copy.deepcopy(self._sources[source_id])
                        for source_id in source_ids
                    ],
                    "inspectable_dimensions": self._inspectable_card_dimensions(code),
                }
            )
        return records

    def _card_plane_outbox(self) -> CardPlaneOutbox:
        try:
            return CardPlaneOutbox(self.state_root)
        except (CardPlaneError, CardPlaneOutboxError, OSError, sqlite3.Error) as exc:
            raise ServiceError(
                "card_plane_unavailable",
                "Card-plane local state is unavailable",
                503,
            ) from exc

    @staticmethod
    def _card_plane_failure(exc: Exception) -> ServiceError:
        return ServiceError(
            "card_plane_contract_rejected",
            "Card-plane operation was rejected by the local contract",
            409,
        )

    def card_plane_status(self) -> Dict[str, Any]:
        try:
            return self._card_plane_outbox().status(self._card_plane_records())
        except (CardPlaneError, CardPlaneOutboxError, OSError, sqlite3.Error) as exc:
            raise self._card_plane_failure(exc) from exc

    def card_plane_delivery_eligibility(self) -> Dict[str, Any]:
        """Report whether current Card events may cross into Overwind.

        This is deliberately independent of the local outbox.  The committed
        catalog contains candidate/inference content whose own provenance says
        review is required, so merely staging or exporting an event cannot make
        it eligible for live delivery.  The read must remain safe even when an
        Overwind credential is present on the same machine.
        """

        records = self._card_plane_records()
        review_required_candidates: List[str] = []
        for record in records:
            card = record["card"]
            facets = card.get("validation_facets", [])
            extensions = card.get("extensions", {})
            provenance = (
                extensions.get("hapa.language.provenance", {})
                if isinstance(extensions, Mapping)
                else {}
            )
            explicitly_requires_review = (
                isinstance(provenance, Mapping)
                and provenance.get("review_required") is True
            )
            candidate_only = (
                not isinstance(facets, list)
                or "accepted_for_teaching" not in facets
                or any(facet in {"candidate", "inference"} for facet in facets)
            )
            if explicitly_requires_review or candidate_only:
                review_required_candidates.append(record["candidate_code"])

        reason_code = (
            "review_required"
            if review_required_candidates
            else "reviewed_event_source_unavailable"
        )
        return {
            "ok": True,
            "schema_version": CARD_PLANE_DELIVERY_ELIGIBILITY_SCHEMA,
            "status": "blocked",
            "reason_code": reason_code,
            "truth_state": "candidate_not_accepted_for_teaching",
            "catalog_count": len(records),
            "review_required_count": len(review_required_candidates),
            "review_required_candidates": sorted(review_required_candidates),
            "eligible_event_count": 0,
            "network_attempted": False,
            "token_loaded": False,
            "outbox_mutated": False,
            "gate": "explicit_reviewer_approval_required_before_delivery",
        }

    def card_plane_export(self) -> Dict[str, Any]:
        try:
            records = self._card_plane_records()
            outbox = self._card_plane_outbox()
            status = outbox.status(records)
            package = build_export_package(
                outbox.plan(records),
                truth_state=status["truth_state"],
                expected_candidate_codes=[
                    record["candidate_code"] for record in records
                ],
            )
            validate_export_package(package)
            return {
                "ok": True,
                "truth_state": status["truth_state"],
                "export": package,
            }
        except (CardPlaneError, CardPlaneOutboxError, OSError, sqlite3.Error) as exc:
            raise self._card_plane_failure(exc) from exc

    def card_plane_stage(
        self, command: Mapping[str, Any], idempotency_key: str
    ) -> Dict[str, Any]:
        value = copy.deepcopy(dict(command))
        if set(value) - {"dry_run"} or not isinstance(
            value.get("dry_run", False), bool
        ):
            raise ServiceError(
                "invalid_request",
                "Card-plane stage accepts only an optional boolean dry_run",
                400,
            )
        key = self._validated_idempotency_key(idempotency_key)
        if value.get("dry_run") is True:
            preview = self.card_plane_export()
            return {
                "ok": True,
                "status": "validated_offline_only",
                "truth_state": preview["truth_state"],
                "staged": 0,
                "live_mutation": False,
                "dry_run": True,
                "export": preview["export"],
            }
        try:
            with self._mutation_operation_lock():
                records = self._card_plane_records()
                outbox = self._card_plane_outbox()
                result = outbox.stage(records, idempotency_key=key)
                status = outbox.status(records)
                package = build_export_package(
                    outbox.plan(records),
                    truth_state=status["truth_state"],
                    expected_candidate_codes=[
                        record["candidate_code"] for record in records
                    ],
                )
                validate_export_package(package)
                result.update(
                    {
                        "truth_state": status["truth_state"],
                        "dry_run": False,
                        "export": package,
                    }
                )
                return result
        except (CardPlaneError, CardPlaneOutboxError, OSError, sqlite3.Error) as exc:
            raise self._card_plane_failure(exc) from exc

    def card_plane_acknowledge(
        self, command: Mapping[str, Any], idempotency_key: str
    ) -> Dict[str, Any]:
        value = copy.deepcopy(dict(command))
        if (
            set(value) not in ({"receipt"}, {"receipt", "dry_run"})
            or not isinstance(value.get("receipt"), Mapping)
            or not isinstance(value.get("dry_run", False), bool)
        ):
            raise ServiceError(
                "invalid_request",
                "Card-plane acknowledgement requires one receipt and optional boolean dry_run",
                400,
            )
        key = self._validated_idempotency_key(idempotency_key)
        try:
            if value.get("dry_run") is True:
                result = self._card_plane_outbox().validate_acknowledgement(
                    value["receipt"]
                )
                result["catalog_truth_state"] = self.card_plane_status()[
                    "truth_state"
                ]
                return result
            with self._mutation_operation_lock():
                result = self._card_plane_outbox().acknowledge(
                    value["receipt"], idempotency_key=key
                )
                result["catalog_truth_state"] = self.card_plane_status()["truth_state"]
                return result
        except (CardPlaneError, CardPlaneOutboxError, OSError, sqlite3.Error) as exc:
            raise self._card_plane_failure(exc) from exc

    def recommendation_policy(self) -> Dict[str, Any]:
        return {"ok": True, "policy": recommendation_policy_projection()}

    def _eligible_lesson_selection(
        self,
        code: str,
        lesson_version: str,
        learner_id: str,
        *,
        revision_states: Optional[List[Dict[str, Any]]] = None,
    ) -> Dict[str, Any]:
        """Select one reviewed later-learner revision without exposing its cohort.

        This is the single selection path used by recommendations, the explicit
        selection surface, and lesson serving.  A revision is eligible only while
        its aggregate is current, its independent review accepted it for later
        learners, and the requesting learner did not contribute source evidence.
        """

        aggregate_id, resolved_code, _card_id, baseline = self._aggregate_identity(
            code, lesson_version
        )
        aggregate_row = self.storage.projection("public", aggregate_id)
        aggregate_version: Optional[int] = None
        aggregate_truth_labels: Dict[str, Any] = {}
        eligible: List[Dict[str, Any]] = []
        if aggregate_row is not None and self._aggregate_is_current(
            aggregate_row["state"]
        ):
            aggregate_version = int(aggregate_row["object_version"])
            aggregate_truth_labels = copy.deepcopy(
                dict(aggregate_row["state"].get("truth_labels", {}))
            )
            candidates = (
                revision_states
                if revision_states is not None
                else self._latest_states(LESSON_REVISION_OBJECT_TYPE)
            )
            eligible = [
                state
                for state in candidates
                if state.get("aggregate_id") == aggregate_id
                and state.get("aggregate_version") == aggregate_version
                and state.get("status") == "reviewed_accepted"
                and state.get("accepted_for_later_learners") is True
                and learner_id not in state.get("source_learner_ids", [])
            ]
        selected = select_lesson_version(baseline, eligible)
        selected_proposal = next(
            (
                state
                for state in eligible
                if state.get("proposal_id") == selected.get("proposal_id")
            ),
            None,
        )
        adapted = selected_proposal is not None
        return {
            "candidate_code": resolved_code,
            "version": selected["version"],
            "baseline_available": baseline,
            "reason": selected["reason"],
            "proposal_id": selected.get("proposal_id"),
            "aggregate_id": aggregate_id if adapted else None,
            "aggregate_version": aggregate_version if adapted else None,
            "teaching_change": (
                copy.deepcopy(selected_proposal.get("teaching_change"))
                if adapted
                else None
            ),
            "adaptation_label": (
                "adapted_from_aggregate_evidence" if adapted else "baseline"
            ),
            "later_learners_only": adapted,
            "proven_better": False,
            "linguistic_truth": False,
            "cultural_truth": False,
            "truth_labels": {
                "claim_class": (
                    aggregate_truth_labels.get(
                        "claim_class", "teaching_effectiveness_candidate"
                    )
                    if adapted
                    else "baseline_candidate_card"
                ),
                "adaptation_label": (
                    "adapted_from_aggregate_evidence" if adapted else "baseline"
                ),
                "proven_better": False,
                "linguistic_truth": False,
                "cultural_truth": False,
                "source_cohort_excluded": adapted,
            },
        }

    def _recommendation_lesson_selections(
        self, learner_id: str
    ) -> Dict[str, Dict[str, Any]]:
        revision_states = self._latest_states(LESSON_REVISION_OBJECT_TYPE)
        selections: Dict[str, Dict[str, Any]] = {}
        for code in sorted(self._cards):
            lesson_version = str(self._cards[code]["identity"]["version"])
            selected = self._eligible_lesson_selection(
                code,
                lesson_version,
                learner_id,
                revision_states=revision_states,
            )
            selections[code] = {
                "version": selected["version"],
                "baseline_available": selected["baseline_available"],
                "proposal_id": selected.get("proposal_id"),
                "adaptation_label": selected["adaptation_label"],
                "later_learners_only": selected["later_learners_only"],
                "proven_better": False,
                "linguistic_truth": False,
                "cultural_truth": False,
            }
        return selections

    @staticmethod
    def _raise_recommendation_error(exc: RecommendationError) -> None:
        if exc.code == "profile_required":
            raise ServiceError(exc.code, exc.message, 409) from exc
        if exc.code.startswith("recommendation_content"):
            raise ServiceError(exc.code, exc.message, 503) from exc
        if exc.code in {
            "invalid_practice_history",
            "invalid_lesson_history",
            "invalid_review_schedule",
            "invalid_trajectory_history",
            "invalid_trajectory_confidence",
            "invalid_error_taxonomy",
            "profile_contract_mismatch",
        }:
            raise ServiceError(exc.code, exc.message, 409) from exc
        raise ServiceError(exc.code, exc.message, 400) from exc

    def recommendation_preview(self, command: Mapping[str, Any]) -> Dict[str, Any]:
        if not isinstance(command, Mapping):
            raise ServiceError(
                "invalid_request", "recommendation preview request is invalid", 400
            )
        learner_value = command.get("learner_id")
        if not isinstance(learner_value, str) or not learner_value.strip():
            raise ServiceError(
                "invalid_request", "recommendation learner_id is invalid", 400
            )
        learner_id = learner_value.strip()
        with self._mutation_operation_lock():
            before = {
                "private_digest": self.storage.projection_digest("private"),
                "public_digest": self.storage.projection_digest("public"),
                "private_events": len(self.storage.events("private")),
                "public_events": len(self.storage.events("public")),
            }
            snapshot_digest = recommendation_digest(
                {
                    "schema_version": "hapa.language.recommendation-snapshot.v1",
                    "learner_id": learner_id,
                    "catalog_digest": self._recommendation_catalog_digest,
                    "private_projection_digest": before["private_digest"],
                    "public_projection_digest": before["public_digest"],
                }
            )
            practices = [
                self._safe_practice_state(state)
                for state in self._latest_states("practice")
            ]
            lessons = self._latest_states("lesson")
            try:
                hypotheses = [
                    copy.deepcopy(hypothesis)
                    for chain in self._trajectory_chain_states()
                    for hypothesis in chain["history"]
                ]
            except ServiceError as exc:
                raise ServiceError(
                    "invalid_trajectory_history",
                    "stored transfer trajectory is invalid",
                    409,
                ) from exc
            try:
                result = project_recommendations(
                    request=command,
                    profiles=self._recommendation_profiles,
                    cards=self._cards,
                    learner_profile=self.profile(learner_id)["profile"],
                    practices=practices,
                    lessons=lessons,
                    hypotheses=hypotheses,
                    snapshot_digest=snapshot_digest,
                    lesson_selections=self._recommendation_lesson_selections(
                        learner_id
                    ),
                )
            except RecommendationError as exc:
                self._raise_recommendation_error(exc)
                raise AssertionError("unreachable")
            after = {
                "private_digest": self.storage.projection_digest("private"),
                "public_digest": self.storage.projection_digest("public"),
                "private_events": len(self.storage.events("private")),
                "public_events": len(self.storage.events("public")),
            }
            if before != after:
                raise ServiceError(
                    "recommendation_snapshot_changed",
                    "local history changed during recommendation preview",
                    409,
                )
            return result

    def _inspectable_card_dimensions(self, code: str) -> Dict[str, Any]:
        """Project six independent first-Card lanes without inventing content."""

        card = self._cards[code]
        graph = self._graphs[code]
        objects = {
            str(item.get("identity", {}).get("global_id")): item
            for item in graph.get("objects", [])
            if isinstance(item, Mapping)
            and isinstance(item.get("identity"), Mapping)
            and isinstance(item.get("identity", {}).get("global_id"), str)
        }
        refs = card.get("graph_refs", {})

        def committed_refs(
            roles: Tuple[str, ...], kinds: Tuple[str, ...]
        ) -> List[str]:
            candidates: List[str] = []
            for role in roles:
                for value in refs.get(role, []):
                    if isinstance(value, str) and value not in candidates:
                        candidates.append(value)
            return [
                value
                for value in candidates
                if value in objects and objects[value].get("kind") in kinds
            ]

        def object_refs(kinds: Tuple[str, ...]) -> List[str]:
            return sorted(
                value
                for value, item in objects.items()
                if item.get("kind") in kinds
            )

        concept = committed_refs(
            ("focal", "contrast"),
            ("meaning_field", "concept_hypothesis", "contrast_set"),
        )
        sense = object_refs(("lexical_sense", "construal"))
        construction = committed_refs(("construction",), ("construction",))
        pronunciation = object_refs(("pronunciation", "prosody"))
        gesture = object_refs(
            ("embodied_form", "contextual_embodied_use", "recorded_performance")
        )
        residual = committed_refs(("residual",), ("semantic_residual",))
        media_gap = str(
            card.get("availability", {})
            .get("gaps", {})
            .get(
                "licensed_audio_video",
                "missing: no licensed pronunciation media was returned",
            )
        )

        def lane(
            key: str,
            values: List[str],
            *,
            absent_status: str,
            absent_reason: str,
            absent_fixture: str = "no_committed_graph_object",
        ) -> Dict[str, Any]:
            available = bool(values)
            return {
                "key": key,
                "status": "available" if available else absent_status,
                "refs": copy.deepcopy(values),
                "reason": (
                    "Exact committed candidate graph references are inspectable; "
                    "this is not teaching acceptance."
                    if available
                    else absent_reason
                ),
                "truth_labels": {
                    "fixture": (
                        "committed_candidate_graph_refs"
                        if available
                        else absent_fixture
                    ),
                    "runtime": (
                        "exact_ref_projection" if available else absent_status
                    ),
                    "teaching": "candidate_not_accepted_for_teaching",
                },
            }

        dimensions = [
            lane(
                "concept",
                concept,
                absent_status="not_asserted",
                absent_reason="No distinct concept object is asserted by the committed fixture.",
            ),
            lane(
                "sense",
                sense,
                absent_status="not_asserted",
                absent_reason="No distinct sense or construal object is asserted by the committed fixture.",
            ),
            lane(
                "construction",
                construction,
                absent_status="not_asserted",
                absent_reason="No distinct construction object is asserted by the committed fixture.",
            ),
            lane(
                "pronunciation",
                pronunciation,
                absent_status="unavailable_missing_licensed_media",
                absent_reason=media_gap,
                absent_fixture="committed_availability_gap",
            ),
            lane(
                "gesture",
                gesture,
                absent_status="not_asserted",
                absent_reason="No embodied or gesture object is asserted by the committed fixture.",
            ),
            lane(
                "residual",
                residual,
                absent_status="not_asserted",
                absent_reason="No semantic residual object is asserted by the committed fixture.",
            ),
        ]
        return {
            "schema_version": "hapa.language.inspectable-card-dimensions.v1",
            "candidate_code": code,
            "dimension_order": [item["key"] for item in dimensions],
            "dimensions": dimensions,
            "truth_boundary": "runtime_projection_of_committed_candidate_fixture",
        }

    def card(self, identifier: str) -> Dict[str, Any]:
        code = self._aliases.get(identifier)
        if code is None:
            code = self._aliases.get(identifier.upper()) if isinstance(identifier, str) else None
        if code is None:
            raise ServiceError("card_not_found", "Card was not found", 404)
        card = self._cards[code]
        source_ids = card.get("graph_refs", {}).get("source", [])
        return {
            "ok": True,
            "candidate_code": code,
            "card": copy.deepcopy(card),
            "graph": copy.deepcopy(self._graphs[code]),
            "claims": copy.deepcopy(self._claims[code]),
            "sources": [copy.deepcopy(self._sources[source_id]) for source_id in source_ids],
            "inspectable_dimensions": self._inspectable_card_dimensions(code),
        }

    get_card = card
    get_status = status
    get_readiness = readiness
    get_capabilities = capabilities

    @staticmethod
    def _text(value: Any, field: str) -> str:
        if not isinstance(value, str) or not value.strip():
            raise ServiceError("invalid_request", "%s must be a non-empty string" % field, 400)
        return value.strip()

    @staticmethod
    def _validated_idempotency_key(value: Any) -> str:
        if not isinstance(value, str) or not IDEMPOTENCY_PATTERN.fullmatch(value):
            raise ServiceError(
                "invalid_idempotency_key",
                "idempotency key must use 1-128 safe characters",
                400,
            )
        return value

    def _code(self, identifier: Any) -> str:
        value = self._text(identifier, "card_id")
        code = self._aliases.get(value) or self._aliases.get(value.upper())
        if code is None:
            raise ServiceError("card_not_found", "Card was not found", 404)
        return code

    def sources(self) -> Dict[str, Any]:
        return {
            "ok": True,
            "count": len(self._sources),
            "status": self._source_registry.get("status", "candidate_registry"),
            "sources": copy.deepcopy(list(self._sources.values())),
        }

    def graph(self, identifier: str) -> Dict[str, Any]:
        code = self._code(identifier)
        return {
            "ok": True,
            "candidate_code": code,
            "graph": copy.deepcopy(self._graphs[code]),
            "claims": copy.deepcopy(self._claims[code]),
        }

    def _latest_states(self, object_type: str) -> List[Dict[str, Any]]:
        states: Dict[str, Tuple[Tuple[int, str, int, str], Dict[str, Any]]] = {}
        for event in self.storage.events("private"):
            projection = event.get("payload", {}).get("projection", {})
            if projection.get("object_type") == object_type:
                object_id = str(projection.get("object_id"))
                version = projection.get("version")
                if not isinstance(version, int) or isinstance(version, bool):
                    continue
                order = (
                    version,
                    str(event.get("feed_id", "")),
                    int(event.get("feed_sequence", -1)),
                    str(event.get("event_id", "")),
                )
                if object_id not in states or order > states[object_id][0]:
                    states[object_id] = (
                        order,
                        copy.deepcopy(dict(projection.get("state", {}))),
                    )
        return [states[key][1] for key in sorted(states)]

    @staticmethod
    def _lineage_artifact_ref(value: Mapping[str, Any]) -> Dict[str, Any]:
        identity = value.get("identity")
        if not isinstance(identity, Mapping):
            raise ServiceError(
                "lineage_content_unavailable",
                "an indexed lineage artifact is unavailable",
                503,
            )
        try:
            return validate_artifact_ref(
                {
                    "artifact_kind": identity.get("entity_kind"),
                    "artifact_id": identity.get("global_id"),
                    "version": identity.get("version"),
                    "digest": sha256_hex(canonical_json(value)),
                }
            )
        except (ContractError, TypeError, ValueError) as exc:
            raise ServiceError(
                "lineage_content_unavailable",
                "an indexed lineage artifact is unavailable",
                503,
            ) from exc

    def _lineage_card_closure(
        self, identifier: Any
    ) -> Tuple[str, str, str, List[Dict[str, Any]], List[Dict[str, Any]]]:
        code = self._code(identifier)
        card = self._cards[code]
        identity = card["identity"]
        card_id = str(identity["global_id"])
        card_version = str(identity["version"])
        refs = card.get("graph_refs", {})
        wanted_graph = {
            str(item)
            for role in (
                "focal",
                "contrast",
                "frame",
                "construal",
                "construction",
                "form",
                "residual",
            )
            for item in refs.get(role, [])
        }
        wanted_claims = {str(item) for item in refs.get("claim", [])}
        wanted_sources = {
            str(item)
            for role in ("source", "evidence")
            for item in refs.get(role, [])
        }
        available: List[Dict[str, Any]] = [self._lineage_artifact_ref(card)]
        evidence: List[Dict[str, Any]] = []
        for value in self._graphs[code].get("objects", []):
            artifact_id = value.get("identity", {}).get("global_id")
            if artifact_id in wanted_graph:
                available.append(self._lineage_artifact_ref(value))
        for value in self._claims[code].get("claims", []):
            artifact_id = value.get("identity", {}).get("global_id")
            if artifact_id in wanted_claims:
                ref = self._lineage_artifact_ref(value)
                available.append(ref)
                evidence.append(ref)
        for artifact_id in sorted(wanted_sources):
            value = self._sources.get(artifact_id)
            if value is None:
                raise ServiceError(
                    "lineage_content_unavailable",
                    "an indexed lineage artifact is unavailable",
                    503,
                )
            ref = self._lineage_artifact_ref(value)
            available.append(ref)
            evidence.append(ref)
        unique_available = {
            canonical_json(item): item for item in available
        }
        unique_evidence = {canonical_json(item): item for item in evidence}
        return (
            code,
            card_id,
            card_version,
            [unique_available[key] for key in sorted(unique_available)],
            [unique_evidence[key] for key in sorted(unique_evidence)],
        )

    def _lineage_available_artifacts(self) -> List[Dict[str, Any]]:
        available: Dict[str, Dict[str, Any]] = {}
        for code in sorted(self._cards):
            for ref in self._lineage_card_closure(code)[3]:
                available[canonical_json(ref)] = ref
        return [available[key] for key in sorted(available)]

    def _lineage_action_states(self) -> List[Dict[str, Any]]:
        return self._latest_states(LINEAGE_ACTION_OBJECT_TYPE)

    def _lineage_projection(self) -> Dict[str, Any]:
        receipts = [
            copy.deepcopy(state["receipt"])
            for state in self._lineage_action_states()
            if isinstance(state.get("receipt"), Mapping)
        ]
        return project_artifact_conflicts(
            receipts,
            available_artifacts=self._lineage_available_artifacts(),
        )

    def _lineage_publication(self, state: Mapping[str, Any]) -> Dict[str, Any]:
        event_id = state.get("public_event_id")
        if not isinstance(event_id, str) or not event_id:
            receipt = state.get("receipt")
            receipt_digest = (
                receipt.get("receipt_digest")
                if isinstance(receipt, Mapping)
                else None
            )
            if (
                not isinstance(receipt_digest, str)
                or re.fullmatch(r"[0-9a-f]{64}", receipt_digest) is None
            ):
                return {
                    "state": "not_queued",
                    "acknowledged": False,
                    "event_id": None,
                    "intent_id": None,
                    "receipt": None,
                }
            candidate = (
                "urn:hapa:language:event:artifact-lineage:" + receipt_digest
            )
            public_event = next(
                (
                    event
                    for event in self.storage.events("public")
                    if event.get("event_id") == candidate
                ),
                None,
            )
            if public_event is None:
                return {
                    "state": "not_queued",
                    "acknowledged": False,
                    "event_id": None,
                    "intent_id": None,
                    "receipt": None,
                }
            if canonical_json(public_event.get("payload")) != canonical_json(receipt):
                raise ServiceError(
                    "lineage_publication_conflict",
                    "lineage publication conflicts with public history",
                    409,
                )
            event_id = candidate
        try:
            stored = self.storage.publication_state(event_id)
        except StorageError as exc:
            raise ServiceError(
                "publication_state_unavailable",
                "lineage publication state is unavailable",
                503,
            ) from exc
        acknowledged = stored.get("acknowledged") is True
        receipt = None
        if acknowledged:
            receipt = {
                "feed_key": stored.get("feed_key"),
                "block_index": stored.get("block_index"),
                "feed_length": stored.get("feed_length"),
                "event_id": event_id,
                "digest": stored.get("event_digest"),
            }
        return {
            "state": "acknowledged" if acknowledged else "local_unacknowledged",
            "acknowledged": acknowledged,
            "event_id": event_id,
            "intent_id": stored.get("intent_id"),
            "receipt": receipt,
        }

    def _lineage_record(self, state: Mapping[str, Any]) -> Dict[str, Any]:
        publication = self._lineage_publication(state)
        custody = (
            "local_private"
            if publication["state"] == "not_queued"
            else publication["state"]
        )
        return {
            "action_id": state.get("action_id"),
            "version": state.get("version"),
            "custody_state": custody,
            "action": copy.deepcopy(state.get("action")),
            "receipt": copy.deepcopy(state.get("receipt")),
            "public_event_id": publication["event_id"],
            "publication": publication,
        }

    def _lineage_records(self) -> List[Dict[str, Any]]:
        records = [self._lineage_record(state) for state in self._lineage_action_states()]
        records.sort(key=lambda item: str(item.get("action_id")))
        return records

    @staticmethod
    def _lineage_custody_summary(
        records: List[Mapping[str, Any]], *, peer_observed: int = 0
    ) -> Dict[str, int]:
        result = {
            "local_private": 0,
            "local_unacknowledged": 0,
            "acknowledged": 0,
            "peer_observed": peer_observed,
        }
        for record in records:
            custody = record.get("custody_state")
            if custody in result and custody != "peer_observed":
                result[str(custody)] += 1
        return result

    def lineage_actions(self) -> Dict[str, Any]:
        projection = self._lineage_projection()
        records = self._lineage_records()
        return {
            "ok": True,
            "schema_version": LINEAGE_ACTION_LIST_SCHEMA,
            "projection_digest": projection["projection_digest"],
            "count": len(records),
            "actions": records,
            "custody_summary": self._lineage_custody_summary(records),
            "peer_observation_status": "not_materialized_by_resident_workbench",
        }

    def lineage_conflicts(self) -> Dict[str, Any]:
        projection = self._lineage_projection()
        records = self._lineage_records()
        if not projection["receipts"]:
            status = "empty"
        elif projection["conflicts"]:
            status = "conflicted"
        elif projection["pending_refs"] or projection["quarantine"]:
            status = "partial"
        else:
            status = "ready"
        return {
            "ok": True,
            "schema_version": LINEAGE_WORKBENCH_SCHEMA,
            "status": status,
            "projection_digest": projection["projection_digest"],
            "merge_policy": copy.deepcopy(projection["merge_policy"]),
            "custody_summary": self._lineage_custody_summary(records),
            "conflict_count": len(projection["conflicts"]),
            "conflicts": copy.deepcopy(projection["conflicts"]),
            "pending_ref_count": len(projection["pending_refs"]),
            "quarantine_count": len(projection["quarantine"]),
            "available_artifact_refs": self._lineage_available_artifacts(),
            "peer_observation_status": "not_materialized_by_resident_workbench",
        }

    def lineage_conflict(self, artifact_id: Any) -> Dict[str, Any]:
        if (
            not isinstance(artifact_id, str)
            or LINEAGE_ARTIFACT_ID_PATTERN.fullmatch(artifact_id) is None
        ):
            raise ServiceError(
                "invalid_artifact_id", "artifact identity is invalid", 400
            )
        projection = self._lineage_projection()
        conflicts = [
            copy.deepcopy(conflict)
            for conflict in projection["conflicts"]
            if any(
                ref.get("artifact_id") == artifact_id
                for ref in conflict.get("artifact_refs", [])
            )
        ]
        artifacts = [
            copy.deepcopy(artifact)
            for artifact in projection["artifacts"]
            if artifact.get("ref", {}).get("artifact_id") == artifact_id
        ]
        pending = [
            copy.deepcopy(item)
            for item in projection["pending_refs"]
            if item.get("ref", {}).get("artifact_id") == artifact_id
        ]
        relation_ids = set()
        relations = []
        for relation in projection["relations"]:
            refs = list(relation.get("inputs", []))
            if isinstance(relation.get("result"), Mapping):
                refs.append(relation["result"])
            if any(ref.get("artifact_id") == artifact_id for ref in refs):
                relations.append(copy.deepcopy(relation))
                relation_ids.add(relation.get("action_id"))
        records = [
            record
            for record in self._lineage_records()
            if record.get("action_id") in relation_ids
        ]
        if not (conflicts or artifacts or pending or relations):
            raise ServiceError(
                "artifact_not_found", "lineage artifact was not found", 404
            )
        card_ids = {
            record.get("action", {}).get("card_id")
            for record in records
            if isinstance(record.get("action"), Mapping)
        }
        registers = [
            copy.deepcopy(item)
            for item in projection["presentation_registers"]
            if item.get("card_id") in card_ids
        ]
        return {
            "ok": True,
            "schema_version": LINEAGE_CONFLICT_DETAIL_SCHEMA,
            "artifact_id": artifact_id,
            "projection_digest": projection["projection_digest"],
            "conflict_count": len(conflicts),
            "conflicts": conflicts,
            "artifacts": artifacts,
            "relations": relations,
            "actions": records,
            "presentation_registers": registers,
            "pending_refs": pending,
            "custody_summary": self._lineage_custody_summary(records),
            "peer_observation_status": "not_materialized_by_resident_workbench",
        }

    @staticmethod
    def _lineage_command(value: Mapping[str, Any]) -> Dict[str, Any]:
        if not isinstance(value, Mapping):
            raise ServiceError(
                "invalid_lineage_action", "lineage action command is invalid", 400
            )
        allowed = {
            "schema_version",
            "action",
            "actor_id",
            "card_id",
            "card_version",
            "inputs",
            "result",
            "scope",
            "evidence_refs",
            "governance_ref",
            "presentation",
            "expected_projection_digest",
        }
        required = {
            "schema_version",
            "action",
            "actor_id",
            "card_id",
            "card_version",
            "inputs",
            "expected_projection_digest",
        }
        if set(value) - allowed or required - set(value):
            raise ServiceError(
                "invalid_lineage_action", "lineage action command is invalid", 400
            )
        command = copy.deepcopy(dict(value))
        command.setdefault("result", None)
        command.setdefault("scope", None)
        command.setdefault("evidence_refs", [])
        command.setdefault("governance_ref", None)
        command.setdefault("presentation", None)
        if (
            command["schema_version"] != LINEAGE_ACTION_COMMAND_SCHEMA
            or command["action"] not in LINEAGE_ACTION_COMMANDS
            or not isinstance(command["expected_projection_digest"], str)
            or re.fullmatch(r"[0-9a-f]{64}", command["expected_projection_digest"])
            is None
        ):
            raise ServiceError(
                "invalid_lineage_action", "lineage action command is invalid", 400
            )
        if scan_public_payload(command):
            raise ServiceError(
                "lineage_privacy_violation",
                "lineage action contains prohibited private data",
                400,
            )
        return command

    def lineage_action_create(
        self, command: Mapping[str, Any], idempotency_key: str
    ) -> Dict[str, Any]:
        request = self._lineage_command(command)
        key = self._validated_idempotency_key(idempotency_key)
        with self._mutation_operation_lock():
            replay = self._replay("lineage.action", key, request)
            if replay is not None:
                replay_state = replay.get("state")
                action_id = (
                    replay_state.get("action_id")
                    if isinstance(replay_state, Mapping)
                    else None
                )
                replay_action = (
                    replay_state.get("action")
                    if isinstance(replay_state, Mapping)
                    else None
                )
                if (
                    not isinstance(action_id, str)
                    or not action_id.startswith(
                        "urn:hapa:language:lineage-action:"
                    )
                    or LINEAGE_ARTIFACT_ID_PATTERN.fullmatch(action_id) is None
                    or not isinstance(replay_action, Mapping)
                    or replay_action.get("action_id") != action_id
                ):
                    raise ServiceError(
                        "lineage_state_unavailable",
                        "stored lineage action is unavailable",
                        503,
                    )
                latest = self.storage.projection("private", action_id)
                if latest is None:
                    raise ServiceError(
                        "lineage_state_unavailable",
                        "stored lineage action is unavailable",
                        503,
                    )
                record = self._lineage_record(latest["state"])
                projection = self._lineage_projection()
                return {
                    "ok": True,
                    "status": "created",
                    "record": record,
                    "projection_digest": projection["projection_digest"],
                    "conflict_count": len(projection["conflicts"]),
                    "mutation_receipt": copy.deepcopy(replay["receipt"]),
                }
            projection = self._lineage_projection()
            if request["expected_projection_digest"] != projection["projection_digest"]:
                raise ServiceError(
                    "stale_projection", "lineage projection has changed", 409
                )
            code, canonical_card_id, card_version, closure, evidence = (
                self._lineage_card_closure(request["card_id"])
            )
            del code
            if request["card_version"] != card_version:
                raise ServiceError(
                    "stale_card_version", "Card version has changed", 409
                )
            try:
                inputs = [
                    validate_artifact_ref(item)
                    for item in request["inputs"]
                ]
                result = (
                    None
                    if request["result"] is None
                    else validate_artifact_ref(request["result"])
                )
                evidence_refs = [
                    validate_artifact_ref(item)
                    for item in request["evidence_refs"]
                ]
                governance_ref = (
                    None
                    if request["governance_ref"] is None
                    else validate_artifact_ref(request["governance_ref"])
                )
            except (ContractError, TypeError, ValueError) as exc:
                raise ServiceError(
                    "invalid_lineage_action", "lineage action command is invalid", 400
                ) from exc
            permitted = {canonical_json(item) for item in closure}
            local_results: Dict[str, str] = {}
            for state in self._lineage_action_states():
                action = state.get("action")
                if not isinstance(action, Mapping):
                    continue
                produced = action.get("result")
                if (
                    action.get("card_id") == canonical_card_id
                    and action.get("card_version") == card_version
                    and isinstance(produced, Mapping)
                ):
                    produced_key = canonical_json(produced)
                    permitted.add(produced_key)
                    local_results[produced_key] = str(
                        state.get("receipt", {}).get("origin_key", "")
                    )
            input_keys = {canonical_json(item) for item in inputs}
            if not input_keys.issubset(permitted):
                raise ServiceError(
                    "lineage_reference_outside_card",
                    "lineage input is outside the exact Card closure",
                    409,
                )
            evidence_keys = {canonical_json(item) for item in evidence}
            cited_keys = {canonical_json(item) for item in evidence_refs}
            if not cited_keys.issubset(evidence_keys) or (
                request["action"] == "cite"
                and not input_keys.issubset(evidence_keys)
            ):
                raise ServiceError(
                    "lineage_evidence_outside_card",
                    "lineage evidence is outside the exact Card Claim and Source closure",
                    409,
                )
            lifecycle = {
                canonical_json(item["ref"]): item["lifecycle"]
                for item in projection["artifacts"]
            }
            if any(lifecycle.get(item) in {"retracted", "withdrawn"} for item in input_keys):
                raise ServiceError(
                    "inactive_lineage_head", "lineage input is terminal", 409
                )
            if result is not None and canonical_json(result) in permitted:
                raise ServiceError(
                    "lineage_result_exists", "lineage result already exists", 409
                )
            try:
                identity = self._identity_signer.identity()
                key_id = identity.get("key_id")
                if not isinstance(key_id, str) or LINEAGE_KEY_PATTERN.fullmatch(key_id) is None:
                    raise IdentitySidecarError("invalid identity")
            except Exception as exc:
                raise ServiceError(
                    "signing_identity_unavailable",
                    "lineage action requires an available signing identity",
                    503,
                ) from exc
            action_scope = canonical_json(
                {
                    "idempotency_key": key,
                    "origin_key": key_id,
                }
            )
            action_id = "urn:hapa:language:lineage-action:" + str(
                uuid.uuid5(
                    uuid.NAMESPACE_URL,
                    "hapa-language:lineage.action:" + action_scope,
                )
            )
            if request["action"] == "retract" and any(
                local_results.get(item) != key_id for item in input_keys
            ):
                raise ServiceError(
                    "terminal_origin_denied",
                    "only the exact artifact origin may retract it",
                    409,
                )
            exact_action = "merge" if request["action"] == "compatible_merge" else request["action"]
            strategy = "presentation_mvr" if request["action"] == "compatible_merge" else None
            expected_heads = (
                inputs
                if exact_action in {"fork", "merge", "supersede", "retract"}
                else []
            )
            try:
                action = create_lineage_action(
                    action_id=action_id,
                    action=exact_action,
                    strategy=strategy,
                    actor_ref={
                        "actor_id": request["actor_id"],
                        "key_id": key_id,
                    },
                    card_id=canonical_card_id,
                    card_version=card_version,
                    inputs=inputs,
                    result=result,
                    expected_heads=expected_heads,
                    occurred_at=utc_now(),
                    scope=request["scope"],
                    evidence_refs=evidence_refs,
                    governance_ref=governance_ref,
                    presentation=request["presentation"],
                )
                receipt = create_lineage_receipt(action, origin_key=key_id)
            except (ContractError, TypeError, ValueError) as exc:
                raise ServiceError(
                    "invalid_lineage_action", "lineage action command is invalid", 400
                ) from exc
            if scan_public_payload(receipt):
                raise ServiceError(
                    "lineage_privacy_violation",
                    "lineage action contains prohibited private data",
                    400,
                )
            state = {
                "schema_version": "hapa.language.lineage-action-record.v1",
                "action_id": action_id,
                "action": action,
                "receipt": receipt,
                "public_event_id": None,
                "privacy_class": "local_private",
                "export_class": "never",
            }
            mutation = self._mutate(
                "lineage.action",
                key,
                action_id,
                LINEAGE_ACTION_OBJECT_TYPE,
                state,
                actor_id=request["actor_id"],
                idempotency_payload=request,
                expected_object_version=0,
                _operation_lock_held=True,
            )
            record = self._lineage_record(mutation["state"])
            next_projection = self._lineage_projection()
            return {
                "ok": True,
                "status": "created",
                "record": record,
                "projection_digest": next_projection["projection_digest"],
                "conflict_count": len(next_projection["conflicts"]),
                "mutation_receipt": mutation["receipt"],
            }

    @staticmethod
    def _lineage_publish_command(value: Mapping[str, Any]) -> Dict[str, Any]:
        if not isinstance(value, Mapping):
            raise ServiceError(
                "invalid_lineage_publish", "lineage publish command is invalid", 400
            )
        allowed = {
            "action_id",
            "expected_version",
            "mode",
            "audience",
            "license",
            "identity_mode",
        }
        if set(value) - allowed or not {
            "action_id",
            "expected_version",
        }.issubset(value):
            raise ServiceError(
                "invalid_lineage_publish", "lineage publish command is invalid", 400
            )
        command = copy.deepcopy(dict(value))
        command.setdefault("mode", "queue")
        command.setdefault("audience", "public")
        command.setdefault("license", "CC-BY-4.0")
        command.setdefault("identity_mode", "signed_origin")
        action_id = command["action_id"]
        version = command["expected_version"]
        if (
            not isinstance(action_id, str)
            or not action_id.startswith("urn:hapa:language:lineage-action:")
            or LINEAGE_ARTIFACT_ID_PATTERN.fullmatch(action_id) is None
            or not isinstance(version, int)
            or isinstance(version, bool)
            or version < 1
            or command["mode"] not in {"queue", "push"}
            or command["audience"] != "public"
            or command["license"] != "CC-BY-4.0"
            or command["identity_mode"] != "signed_origin"
            or scan_public_payload(command)
        ):
            raise ServiceError(
                "invalid_lineage_publish", "lineage publish command is invalid", 400
            )
        return command

    def _lineage_action_projection(self, action_id: str) -> Dict[str, Any]:
        projected = self.storage.projection("private", action_id)
        if (
            projected is None
            or projected.get("object_type") != LINEAGE_ACTION_OBJECT_TYPE
            or not isinstance(projected.get("state"), Mapping)
        ):
            raise ServiceError(
                "lineage_action_not_found", "lineage action was not found", 404
            )
        return projected

    def _lineage_queue_publication(
        self,
        state: Mapping[str, Any],
        *,
        audience: str,
        license_id: str,
        identity_mode: str,
    ) -> Tuple[Dict[str, Any], Dict[str, Any]]:
        receipt = state.get("receipt")
        if not isinstance(receipt, Mapping):
            raise ServiceError(
                "lineage_state_unavailable",
                "stored lineage action is unavailable",
                503,
            )
        origin_key = receipt.get("origin_key")
        if not isinstance(origin_key, str):
            raise ServiceError(
                "lineage_state_unavailable",
                "stored lineage action is unavailable",
                503,
            )
        feed_id = LINEAGE_FEED_PREFIX + sha256_hex(origin_key)[:24]
        expected_event_id = (
            "urn:hapa:language:event:artifact-lineage:"
            + str(receipt.get("receipt_digest"))
        )
        public_events = self.storage.events("public")
        existing = next(
            (
                item
                for item in public_events
                if item.get("event_id") == expected_event_id
            ),
            None,
        )
        if existing is not None:
            if (
                canonical_json(existing.get("payload")) != canonical_json(receipt)
                or existing.get("key_id") != origin_key
                or existing.get("feed_id") != feed_id
            ):
                raise ServiceError(
                    "lineage_publication_conflict",
                    "lineage publication conflicts with public history",
                    409,
                )
            event = existing
        else:
            feed_events = self.storage.events("public", feed_id=feed_id)
            previous = feed_events[-1]["digest"] if feed_events else GENESIS_DIGEST
            try:
                event = build_artifact_lineage_event(
                    action=receipt["action"],
                    signer=self._identity_signer,
                    feed_id=feed_id,
                    feed_sequence=len(feed_events),
                    previous_digest=previous,
                    event_id=expected_event_id,
                )
            except (PeerSyncError, IdentitySidecarError, ContractError) as exc:
                raise ServiceError(
                    "signing_identity_unavailable",
                    "lineage publication requires its exact origin signing identity",
                    503,
                ) from exc
            if scan_public_payload(event):
                raise ServiceError(
                    "lineage_privacy_violation",
                    "lineage publication contains prohibited private data",
                    400,
                )
            try:
                appended = self.storage.append_event(
                    "public", event, verifier=self._identity_signer
                )
            except StorageError as exc:
                raise ServiceError(
                    "storage_unavailable", "lineage publication could not be stored", 503
                ) from exc
            if not appended.accepted or appended.quarantined:
                raise ServiceError(
                    "lineage_publication_conflict",
                    "lineage publication conflicts with public history",
                    409,
                )
        intent_id = (
            "urn:hapa:language:publication:artifact-lineage:"
            + str(receipt.get("receipt_digest"))
        )
        try:
            publication = self.storage.queue_publication(
                expected_event_id,
                audience=audience,
                license_id=license_id,
                identity_mode=identity_mode,
                intent_id=intent_id,
            )
        except StorageError as exc:
            raise ServiceError(
                "lineage_publication_conflict",
                "lineage publication intent conflicts with stored policy",
                409,
            ) from exc
        return copy.deepcopy(event), copy.deepcopy(publication)

    def lineage_publish(
        self, command: Mapping[str, Any], idempotency_key: str
    ) -> Dict[str, Any]:
        request = self._lineage_publish_command(command)
        key = self._validated_idempotency_key(idempotency_key)
        action_id = request["action_id"]
        replay_receipt: Optional[Mapping[str, Any]] = None
        with self._mutation_operation_lock():
            replay = self._replay("lineage.publish", key, request)
            projected = self._lineage_action_projection(action_id)
            if replay is not None:
                replay_receipt = replay["receipt"]
                state = projected["state"]
                event_id = state.get("public_event_id")
                if not isinstance(event_id, str):
                    raise ServiceError(
                        "lineage_state_unavailable",
                        "stored lineage publication is unavailable",
                        503,
                    )
            else:
                actual_version = int(projected["object_version"])
                if actual_version != request["expected_version"]:
                    raise ServiceError(
                        "stale_version", "stored lineage action version has changed", 409
                    )
                state = copy.deepcopy(dict(projected["state"]))
                event, _publication = self._lineage_queue_publication(
                    state,
                    audience=request["audience"],
                    license_id=request["license"],
                    identity_mode=request["identity_mode"],
                )
                event_id = str(event["event_id"])
                state["public_event_id"] = event_id
                mutation = self._mutate(
                    "lineage.publish",
                    key,
                    action_id,
                    LINEAGE_ACTION_OBJECT_TYPE,
                    state,
                    actor_id="local-publisher",
                    idempotency_payload=request,
                    expected_object_version=actual_version,
                    _operation_lock_held=True,
                )
                replay_receipt = mutation["receipt"]
        if request["mode"] == "push":
            internal_key = "lineage.push." + sha256_hex(
                key + ":" + str(event_id)
            )[:48]
            pushed = self.sync_push({"event_id": event_id}, internal_key)
            if pushed.get("acknowledged") is not True:
                raise ServiceError(
                    "publication_receipt_unavailable",
                    "lineage publication has no verified acknowledgement receipt",
                    503,
                )
        latest = self._lineage_action_projection(action_id)
        record = self._lineage_record(latest["state"])
        return {
            "ok": True,
            "status": (
                "acknowledged"
                if record["publication"]["acknowledged"]
                else "queued"
            ),
            "record": record,
            "publication": copy.deepcopy(record["publication"]),
            "mutation_receipt": copy.deepcopy(replay_receipt),
        }

    def lineage_trust(self) -> Dict[str, Any]:
        states = []
        for state in self._latest_states(LINEAGE_TRUST_OBJECT_TYPE):
            states.append(
                {
                    "key_id": state.get("key_id"),
                    "state": state.get("state"),
                    "reason_code": state.get("reason_code"),
                    "version": state.get("version"),
                    "updated_at": state.get("updated_at"),
                }
            )
        states.sort(key=lambda item: str(item.get("key_id")))
        digest = sha256_hex(canonical_json(states))
        return {
            "ok": True,
            "schema_version": LINEAGE_TRUST_REGISTRY_SCHEMA,
            "policy": {
                "basis": "exact_signing_key_only",
                "unknown": "quarantine",
                "aliases": "never_authoritative",
                "feed_ids": "observational_not_trust_bearers",
                "cultural_authority": "not_inferred",
            },
            "count": len(states),
            "states": states,
            "digest": digest,
        }

    @staticmethod
    def _lineage_trust_command(value: Mapping[str, Any]) -> Dict[str, Any]:
        if not isinstance(value, Mapping) or set(value) != {
            "key_id",
            "state",
            "reason_code",
            "expected_version",
        }:
            raise ServiceError(
                "invalid_lineage_trust", "lineage trust command is invalid", 400
            )
        command = copy.deepcopy(dict(value))
        version = command["expected_version"]
        if (
            not isinstance(command["key_id"], str)
            or LINEAGE_KEY_PATTERN.fullmatch(command["key_id"]) is None
            or command["state"] not in LINEAGE_TRUST_STATES
            or not isinstance(command["reason_code"], str)
            or len(command["reason_code"]) > 128
            or LINEAGE_REASON_PATTERN.fullmatch(command["reason_code"]) is None
            or not isinstance(version, int)
            or isinstance(version, bool)
            or version < 0
            or scan_public_payload(command)
        ):
            raise ServiceError(
                "invalid_lineage_trust", "lineage trust command is invalid", 400
            )
        return command

    def lineage_trust_set(
        self, command: Mapping[str, Any], idempotency_key: str
    ) -> Dict[str, Any]:
        request = self._lineage_trust_command(command)
        key = self._validated_idempotency_key(idempotency_key)
        object_id = "lineage-trust:" + sha256_hex(request["key_id"])
        with self._mutation_operation_lock():
            replay = self._replay("lineage.trust", key, request)
            if replay is not None:
                projected = self.storage.projection("private", object_id)
                if projected is None:
                    raise ServiceError(
                        "lineage_trust_unavailable",
                        "stored lineage trust state is unavailable",
                        503,
                    )
                trust = copy.deepcopy(projected["state"])
                mutation_receipt = replay["receipt"]
            else:
                state = {
                    "schema_version": "hapa.language.lineage-trust-record.v1",
                    "key_id": request["key_id"],
                    "state": request["state"],
                    "reason_code": request["reason_code"],
                    "updated_at": utc_now(),
                    "privacy_class": "local_private",
                    "export_class": "never",
                }
                mutation = self._mutate(
                    "lineage.trust",
                    key,
                    object_id,
                    LINEAGE_TRUST_OBJECT_TYPE,
                    state,
                    actor_id="local-operator",
                    idempotency_payload=request,
                    expected_object_version=request["expected_version"],
                    _operation_lock_held=True,
                )
                trust = mutation["state"]
                mutation_receipt = mutation["receipt"]
        return {
            "ok": True,
            "status": "updated",
            "trust": {
                name: copy.deepcopy(trust.get(name))
                for name in (
                    "key_id",
                    "state",
                    "reason_code",
                    "version",
                    "updated_at",
                )
            },
            "registry": self.lineage_trust(),
            "mutation_receipt": mutation_receipt,
        }

    @contextmanager
    def _mutation_operation_lock(self) -> Iterator[None]:
        """Serialize one read/version-check/append mutation across processes."""

        timeout_seconds = max(0.001, self.storage.busy_timeout_ms / 1000.0)
        with self._mutation_lock:
            try:
                with CrossProcessMutationLock(
                    self._process_mutation_lock_path,
                    timeout_seconds=timeout_seconds,
                ):
                    yield
            except MutationLockError as exc:
                raise ServiceError(
                    "mutation_lock_unavailable",
                    "local mutation lock is unavailable",
                    503,
                ) from exc

    def _mutate(
        self,
        operation: str,
        idempotency_key: str,
        object_id: str,
        object_type: str,
        state: Mapping[str, Any],
        *,
        actor_id: str = "local-user",
        idempotency_payload: Optional[Mapping[str, Any]] = None,
        expected_object_version: Optional[int] = None,
        _operation_lock_held: bool = False,
    ) -> Dict[str, Any]:
        key = self._validated_idempotency_key(idempotency_key)
        event_id = "urn:hapa:language:event:" + str(
            uuid.uuid5(uuid.NAMESPACE_URL, "hapa-language:%s:%s" % (operation, key))
        )
        stable_state = dict(idempotency_payload) if idempotency_payload is not None else {
            name: value for name, value in state.items()
            if name != "version" and not name.endswith("_at")
        }
        request_digest = sha256_hex(
            json.dumps(stable_state, ensure_ascii=False, allow_nan=False, separators=(",", ":"), sort_keys=True)
        )
        feed_id = "hapa.language.private.local"
        operation_lock = (
            nullcontext()
            if _operation_lock_held
            else self._mutation_operation_lock()
        )
        with operation_lock:
            events = self.storage.events("private")
            existing = next((item for item in events if item.get("event_id") == event_id), None)
            if existing is not None:
                if existing.get("payload", {}).get("request_digest") != request_digest:
                    raise ServiceError(
                        "idempotency_conflict",
                        "idempotency key was already used for a different request",
                        409,
                    )
                prior = existing.get("payload", {}).get("projection", {}).get("state", {})
                return {
                    "ok": True,
                    "receipt": {
                        "event_id": event_id,
                        "digest": existing.get("digest"),
                        "partition": "private",
                        "accepted": True,
                        "idempotent": True,
                        "operation": operation,
                    },
                    "state": copy.deepcopy(dict(prior)),
                }
            current = self.storage.projection("private", object_id)
            if expected_object_version is not None:
                actual_version = 0 if current is None else int(current["object_version"])
                if actual_version != expected_object_version:
                    raise ServiceError("stale_version", "stored version has changed", 409)
            version = 1 if current is None else int(current["object_version"]) + 1
            next_state = copy.deepcopy(dict(state))
            next_state["version"] = version
            feed_events = self.storage.events("private", feed_id=feed_id)
            previous = feed_events[-1]["digest"] if feed_events else GENESIS_DIGEST
            event = create_event(
                event_type=operation,
                aggregate_id=object_id,
                aggregate_type=object_type,
                aggregate_version=version,
                feed_id=feed_id,
                feed_sequence=len(feed_events),
                previous_digest=previous,
                actor_id=self._text(actor_id, "actor_id"),
                payload={
                    "idempotency_key": key,
                    "request_digest": request_digest,
                    "projection": {
                        "object_id": object_id,
                        "object_type": object_type,
                        "version": version,
                        "operation": "upsert",
                        "state": next_state,
                    },
                },
                privacy_class="local_private",
                export_class="never",
                event_id=event_id,
            )
            try:
                appended = self.storage.append_event("private", event)
            except StorageError as exc:
                raise ServiceError("storage_unavailable", "mutation could not be stored", 503) from exc
            if not appended.accepted or appended.quarantined:
                raise ServiceError("mutation_conflict", "mutation conflicted with stored history", 409)
            receipt = appended.as_dict()
            receipt["operation"] = operation
            return {"ok": True, "receipt": receipt, "state": next_state}

    def _replay(
        self, operation: str, idempotency_key: str, command: Mapping[str, Any]
    ) -> Optional[Dict[str, Any]]:
        key = self._validated_idempotency_key(idempotency_key)
        event_id = "urn:hapa:language:event:" + str(
            uuid.uuid5(uuid.NAMESPACE_URL, "hapa-language:%s:%s" % (operation, key))
        )
        existing = next(
            (item for item in self.storage.events("private") if item.get("event_id") == event_id),
            None,
        )
        if existing is None:
            return None
        digest = sha256_hex(
            json.dumps(dict(command), ensure_ascii=False, allow_nan=False, separators=(",", ":"), sort_keys=True)
        )
        if existing.get("payload", {}).get("request_digest") != digest:
            raise ServiceError(
                "idempotency_conflict",
                "idempotency key was already used for a different request",
                409,
            )
        state = existing.get("payload", {}).get("projection", {}).get("state", {})
        return {
            "ok": True,
            "receipt": {
                "event_id": event_id,
                "digest": existing.get("digest"),
                "partition": "private",
                "accepted": True,
                "idempotent": True,
                "operation": operation,
            },
            "state": copy.deepcopy(dict(state)),
        }

    @staticmethod
    def _profile_id(learner_id: str) -> str:
        return "profile:" + learner_id

    @staticmethod
    def _default_consents(learner_id: str) -> Dict[str, Dict[str, Any]]:
        return {
            purpose: {
                "learner_id": learner_id,
                "purpose": purpose,
                "allowed": False,
                "status": "not_granted",
                "capability": "unavailable",
                "decided_at": None,
                "revoked_at": None,
            }
            for purpose in ("voice_capture", "peer_sync")
        }

    def profile(self, learner_id: str = "learner:local") -> Dict[str, Any]:
        learner = self._text(learner_id, "learner_id")
        row = self.storage.projection("private", self._profile_id(learner))
        if row is None:
            profile: Dict[str, Any] = {
                "learner_id": learner,
                "onboarding_complete": False,
                "known_languages": [],
                "goals": [],
                "privacy_defaults": {
                    "learner_data": "private_local",
                    "raw_attempt_export": "never",
                    "public_contributions": "separate_explicit_consent",
                },
                "preferences": {
                    "voice": "not_now",
                    "sync": "local_only",
                },
                "custody": "local_private",
                "export_class": "never",
                "status": "empty",
            }
        else:
            profile = copy.deepcopy(dict(row.get("state", {})))
        consents = self._default_consents(learner)
        for consent in self._latest_states("profile_consent"):
            purpose = consent.get("purpose")
            if consent.get("learner_id") == learner and purpose in consents:
                consents[str(purpose)] = copy.deepcopy(consent)
        profile["consents"] = consents
        return {"ok": True, "profile": profile}

    @staticmethod
    def _profile_values(
        value: Any,
        field: str,
        *,
        maximum: int,
        maximum_length: int = 80,
        normalize_nfc: bool = False,
    ) -> List[str]:
        if not isinstance(value, list) or not value or len(value) > maximum:
            raise ServiceError(
                "invalid_request",
                "%s must be a non-empty list with at most %d values" % (field, maximum),
                400,
            )
        result: List[str] = []
        seen = set()
        for item in value:
            if not isinstance(item, str) or not item.strip():
                raise ServiceError("invalid_request", "%s contains an invalid value" % field, 400)
            normalized = item.strip()
            if normalize_nfc:
                normalized = unicodedata.normalize("NFC", normalized)
            if (
                len(normalized) > maximum_length
                or any(ord(character) < 32 or ord(character) == 127 for character in normalized)
            ):
                raise ServiceError("invalid_request", "%s contains an invalid value" % field, 400)
            key = normalized.casefold()
            if key in seen:
                raise ServiceError("invalid_request", "%s must not repeat values" % field, 400)
            seen.add(key)
            result.append(normalized)
        return result

    def profile_onboard(
        self, command: Mapping[str, Any], idempotency_key: str
    ) -> Dict[str, Any]:
        allowed_fields = {
            "learner_id", "known_languages", "goals", "privacy_acknowledged",
            "voice_preference", "sync_preference",
        }
        if set(command) - allowed_fields:
            raise ServiceError("invalid_request", "onboarding request contains unknown fields", 400)
        learner = self._text(command.get("learner_id", "learner:local"), "learner_id")
        replay = self._replay("profile.onboarded", idempotency_key, command)
        if replay is not None:
            replay["profile"] = replay.pop("state")
            replay["profile"]["consents"] = self.profile(learner)["profile"]["consents"]
            return replay
        if self.storage.projection("private", self._profile_id(learner)) is not None:
            raise ServiceError("profile_exists", "onboarding is already complete", 409)
        languages = self._profile_values(
            command.get("known_languages"),
            "known_languages",
            maximum=12,
            maximum_length=64,
            normalize_nfc=True,
        )
        goals = self._profile_values(command.get("goals"), "goals", maximum=8)
        supported_goals = {
            "notice_meaning_differences", "conversation", "reading_writing",
            "heritage_reconnection", "travel_daily_life", "teaching_research",
        }
        if any(goal not in supported_goals for goal in goals):
            raise ServiceError("invalid_request", "goals contains an unsupported value", 400)
        if command.get("privacy_acknowledged") is not True:
            raise ServiceError("privacy_acknowledgement_required", "private defaults must be acknowledged", 400)
        voice = command.get("voice_preference", "not_now")
        sync = command.get("sync_preference", "local_only")
        if voice not in {"not_now", "ask_if_available"}:
            raise ServiceError("invalid_request", "voice_preference is unsupported", 400)
        if sync not in {"local_only", "ask_if_available"}:
            raise ServiceError("invalid_request", "sync_preference is unsupported", 400)
        now = utc_now()
        profile = {
            "learner_id": learner,
            "onboarding_complete": True,
            "known_languages": languages,
            "goals": goals,
            "privacy_defaults": {
                "learner_data": "private_local",
                "raw_attempt_export": "never",
                "public_contributions": "separate_explicit_consent",
            },
            "privacy_acknowledgement": {
                "acknowledged": True,
                "policy_version": "hapa.language.private-defaults.v1",
                "recorded_at": now,
            },
            "preferences": {"voice": voice, "sync": sync},
            "custody": "local_private",
            "export_class": "never",
            "status": "ready",
            "created_at": now,
            "updated_at": now,
        }
        result = self._mutate(
            "profile.onboarded", idempotency_key, self._profile_id(learner),
            "learner_profile", profile, actor_id=learner, idempotency_payload=command,
        )
        result["profile"] = result.pop("state")
        result["profile"]["consents"] = self._default_consents(learner)
        return result

    def profile_consent(
        self, command: Mapping[str, Any], idempotency_key: str
    ) -> Dict[str, Any]:
        if set(command) - {"learner_id", "purpose", "allowed"}:
            raise ServiceError("invalid_request", "consent request contains unknown fields", 400)
        learner = self._text(command.get("learner_id", "learner:local"), "learner_id")
        if self.storage.projection("private", self._profile_id(learner)) is None:
            raise ServiceError("profile_required", "complete onboarding before changing consent", 409)
        purpose = self._text(command.get("purpose"), "purpose")
        if purpose not in {"voice_capture", "peer_sync"}:
            raise ServiceError("invalid_request", "consent purpose is unsupported", 400)
        allowed = command.get("allowed")
        if not isinstance(allowed, bool):
            raise ServiceError("invalid_request", "allowed must be boolean", 400)
        if allowed:
            raise ServiceError(
                "capability_unavailable",
                "%s consent cannot be granted while the capability is unavailable" % purpose,
                409,
            )
        now = utc_now()
        consent = {
            "learner_id": learner,
            "purpose": purpose,
            "allowed": False,
            "status": "revoked",
            "capability": "unavailable",
            "decided_at": now,
            "revoked_at": now,
        }
        result = self._mutate(
            "profile.consent_revoked", idempotency_key,
            "consent:%s:%s" % (learner, purpose), "profile_consent", consent,
            actor_id=learner, idempotency_payload=command,
        )
        result["consent"] = result.pop("state")
        return result

    @staticmethod
    def _canonical_practice_stage(value: Any, *, default: str = "attempt") -> str:
        stage = default if value is None else value
        aliases = {
            "lesson_player_completion": "novel_application",
            "scene_elicitation": "initial_interpretation",
            "transfer_detection": "attempt",
            "contrast_construal": "revised_interpretation",
            "forms": "intervention",
            "residual": "revised_interpretation",
            "production": "novel_application",
            "teach_back": "novel_application",
            "contribution_invitation": "novel_application",
            "delayed_review_handoff": "delayed_recall",
        }
        if not isinstance(stage, str):
            raise ServiceError("invalid_practice_evidence", "practice evidence is invalid", 400)
        canonical = aliases.get(stage, stage)
        if canonical not in TRAJECTORY_STAGES:
            raise ServiceError("invalid_practice_evidence", "practice evidence is invalid", 400)
        return canonical

    @classmethod
    def _normalize_practice_mastery(
        cls, value: Any, *, event_stage: str
    ) -> Dict[str, Dict[str, Any]]:
        if value is None:
            raw: Mapping[str, Any] = {}
        elif isinstance(value, Mapping):
            raw = value
        else:
            raise ServiceError("invalid_practice", "mastery must be an object", 400)
        aliases = {"interpretation": "conceptual_interpretation"}
        source_aliases = {"facilitator_observation": "direct_observation"}
        v2_fields = {
            "value", "evidence_strength", "evidence_source", "uncertainty",
            "source_stage", "observed", "mastery_claimed",
        }
        adapter_fields = {
            "value", "rating", "evidence_strength", "evidence_kind",
            "source_stage", "mastery_claimed",
        }
        normalized: Dict[str, Dict[str, Any]] = {}
        for supplied_name, supplied_row in raw.items():
            name = aliases.get(str(supplied_name), str(supplied_name))
            if name not in MASTERY_DIMENSIONS or name in normalized or not isinstance(supplied_row, Mapping):
                raise ServiceError("invalid_practice_evidence", "practice evidence is invalid", 400)
            row = dict(supplied_row)
            if set(row) - (v2_fields | adapter_fields):
                raise ServiceError("invalid_practice_evidence", "practice evidence is invalid", 400)
            if set(v2_fields).issubset(row):
                normalized[name] = {field: copy.deepcopy(row[field]) for field in v2_fields}
                continue
            value_number = row.get("value")
            strength = row.get("evidence_strength", 0)
            if value_number is not None and (
                isinstance(value_number, bool)
                or not isinstance(value_number, (int, float))
                or not math.isfinite(float(value_number))
                or not 0 <= float(value_number) <= 1
            ):
                raise ServiceError("invalid_practice_evidence", "practice evidence is invalid", 400)
            if (
                isinstance(strength, bool)
                or not isinstance(strength, (int, float))
                or not math.isfinite(float(strength))
                or not 0 <= float(strength) <= 1
            ):
                raise ServiceError("invalid_practice_evidence", "practice evidence is invalid", 400)
            if "rating" in row and row["rating"] not in {
                "not_recorded", "not_yet", "with_support", "independent",
            }:
                raise ServiceError("invalid_practice_evidence", "practice evidence is invalid", 400)
            source = source_aliases.get(row.get("evidence_kind"), row.get("evidence_kind"))
            observed = (
                value_number is not None
                and isinstance(strength, (int, float))
                and not isinstance(strength, bool)
                and float(strength) > 0
            )
            if source is None:
                source = "self_report" if observed else "unobserved"
            if not observed:
                value_number = None
                strength = 0
                source = "unobserved"
            source_stage = row.get("source_stage")
            canonical_source_stage = (
                event_stage
                if source_stage is None
                else cls._canonical_practice_stage(source_stage, default=event_stage)
            )
            uncertainty = 1.0 if not observed else max(0.0, min(1.0, 1.0 - float(strength)))
            normalized[name] = {
                "value": value_number,
                "evidence_strength": strength,
                "evidence_source": source,
                "uncertainty": uncertainty,
                "source_stage": canonical_source_stage,
                "observed": observed,
                "mastery_claimed": row.get("mastery_claimed", False),
            }
        for name in CORE_MASTERY_DIMENSIONS:
            normalized.setdefault(
                name,
                {
                    "value": None,
                    "evidence_strength": 0,
                    "evidence_source": "unobserved",
                    "uncertainty": 1.0,
                    "source_stage": event_stage,
                    "observed": False,
                    "mastery_claimed": False,
                },
            )
        return normalized

    @staticmethod
    def _safe_practice_state(state: Mapping[str, Any]) -> Dict[str, Any]:
        safe = copy.deepcopy(dict(state))
        safe.pop("private_evidence", None)
        safe.pop("aggregate_consent_epoch", None)
        consent = safe.pop("consent", None)
        retention = safe.pop("retention", None)
        if isinstance(consent, Mapping):
            safe["consent_status"] = {
                purpose: {
                    "allowed": record.get("allowed") is True,
                    "revoked": bool(record.get("revoked_at")),
                }
                for purpose, record in sorted(consent.items())
                if isinstance(record, Mapping)
            }
        if isinstance(retention, Mapping):
            safe["retention_status"] = {
                "policy": retention.get("policy"),
                "delete_after": retention.get("delete_after"),
                "withdrawal_state": retention.get("withdrawal_state"),
            }
        safe["evidence_custody"] = "private_learner_non_exportable"
        return safe

    @staticmethod
    def _learning_object_id(prefix: str, *parts: str) -> str:
        return "%s:%s" % (prefix, sha256_hex("|".join(parts)))

    def _learning_consent_id(
        self, learner_id: str, card_id: str, lesson_version: str
    ) -> str:
        return self._learning_object_id(
            "aggregate-consent", learner_id, card_id, lesson_version
        )

    def _active_learning_consent(
        self, learner_id: str, card_id: str, lesson_version: str
    ) -> Optional[Dict[str, Any]]:
        row = self.storage.projection(
            "private", self._learning_consent_id(learner_id, card_id, lesson_version)
        )
        if row is None or row.get("object_type") != LEARNING_CONSENT_OBJECT_TYPE:
            return None
        state = row.get("state", {})
        if (
            state.get("schema_version") != LEARNING_CONSENT_SCHEMA
            or state.get("allowed") is not True
            or state.get("status") != "active"
            or state.get("scope") != ["lesson-effectiveness"]
        ):
            return None
        return copy.deepcopy(dict(state))

    @staticmethod
    def _dimension_summary(rows: List[Tuple[str, Mapping[str, Any]]]) -> Dict[str, Any]:
        observed = [(event_id, row) for event_id, row in rows if row.get("observed") is True]
        if not observed:
            return {
                "observation_count": 0,
                "evidence_weighted_value": None,
                "mean_evidence_strength": 0.0,
                "mean_uncertainty": 1.0,
                "uncertainty_range": [1.0, 1.0],
                "evidence_sources": [],
                "evidence_ids": [],
                "latest": None,
                "mastery_claimed": False,
            }
        strengths = [float(row["evidence_strength"]) for _event_id, row in observed]
        uncertainties = [float(row["uncertainty"]) for _event_id, row in observed]
        weighted = sum(float(row["value"]) * float(row["evidence_strength"]) for _event_id, row in observed)
        total_strength = sum(strengths)
        latest_id, latest_row = observed[-1]
        return {
            "observation_count": len(observed),
            "evidence_weighted_value": round(weighted / total_strength, 4) if total_strength else None,
            "mean_evidence_strength": round(sum(strengths) / len(strengths), 4),
            "mean_uncertainty": round(sum(uncertainties) / len(uncertainties), 4),
            "uncertainty_range": [round(min(uncertainties), 4), round(max(uncertainties), 4)],
            "evidence_sources": sorted({str(row["evidence_source"]) for _event_id, row in observed}),
            "evidence_ids": [event_id for event_id, _row in observed],
            "latest": {
                "evidence_id": latest_id,
                "value": latest_row["value"],
                "evidence_strength": latest_row["evidence_strength"],
                "evidence_source": latest_row["evidence_source"],
                "uncertainty": latest_row["uncertainty"],
                "source_stage": latest_row["source_stage"],
                "mastery_claimed": False,
            },
            "mastery_claimed": False,
        }

    def progress(self, learner_id: str = "learner:local") -> Dict[str, Any]:
        learner = self._text(learner_id, "learner_id")
        practices = [item for item in self._latest_states("practice") if item.get("learner_id") == learner]
        reversals = [item for item in self._latest_states("practice_credit") if item.get("learner_id") == learner]
        lessons = [item for item in self._latest_states("lesson") if item.get("learner_id") == learner]
        practices.sort(key=lambda item: (str(item.get("recorded_at", "")), str(item.get("practice_id", ""))))
        reversals.sort(key=lambda item: (str(item.get("recorded_at", "")), str(item.get("reversal_id", ""))))
        lessons.sort(key=lambda item: (str(item.get("completed_at") or item.get("last_step_at") or item.get("started_at", "")), str(item.get("lesson_id", ""))))

        overall_rows: Dict[str, List[Tuple[str, Mapping[str, Any]]]] = {name: [] for name in sorted(MASTERY_DIMENSIONS)}
        card_rows: Dict[str, Dict[str, List[Tuple[str, Mapping[str, Any]]]]] = {}
        stages: set[str] = set()
        form_counts: Dict[str, int] = {}
        concept_counts: Dict[str, int] = {}
        for item in practices:
            practice_id = str(item.get("practice_id", ""))
            card_code = str(item.get("candidate_code", "unknown"))
            per_card = card_rows.setdefault(card_code, {name: [] for name in sorted(MASTERY_DIMENSIONS)})
            for name, row in item.get("mastery", {}).items():
                if name in overall_rows and isinstance(row, Mapping):
                    overall_rows[name].append((practice_id, row))
                    per_card[name].append((practice_id, row))
            stage = item.get("stage")
            if isinstance(stage, str) and stage in TRAJECTORY_STAGES:
                stages.add(stage)
            feedback = item.get("feedback", {})
            if isinstance(feedback, Mapping):
                for code in feedback.get("form_errors", []):
                    form_counts[str(code)] = form_counts.get(str(code), 0) + 1
                for code in feedback.get("concept_errors", []):
                    concept_counts[str(code)] = concept_counts.get(str(code), 0) + 1
        credit_events = [item["credit_event"] for item in practices + reversals if isinstance(item.get("credit_event"), Mapping)]
        try:
            ledger = apply_credit_events(credit_events)
        except ContractError as exc:
            raise ServiceError("practice_ledger_invalid", "stored practice ledger is invalid", 500) from exc
        overall = {name: self._dimension_summary(overall_rows[name]) for name in sorted(overall_rows)}
        cards = {
            code: {name: self._dimension_summary(rows[name]) for name in sorted(rows)}
            for code, rows in sorted(card_rows.items())
        }
        legacy_practices = sum(
            item.get("schema_version") != LEARNER_EVENT_SCHEMA for item in practices
        )
        latest_mastery = (
            copy.deepcopy(practices[-1].get("mastery", {}))
            if practices and practices[-1].get("schema_version") == LEARNER_EVENT_SCHEMA
            else {}
        )
        return {
            "ok": True,
            "progress": {
                "learner_id": learner,
                "practice_events": len(practices),
                "legacy_uncredited_practice_events": legacy_practices,
                "lessons_started": len(lessons),
                "lessons_completed": sum(item.get("status") == "completed" for item in lessons),
                "latest_mastery": latest_mastery,
                "latest_lesson_dimensions": copy.deepcopy(lessons[-1].get("dimensions", {})) if lessons else {},
                "latest_lesson_evidence_status": lessons[-1].get("evidence_status") if lessons else None,
                "character_sheet": {
                    "schema_version": "hapa.language.character-sheet.v1",
                    "dimensions": overall,
                    "cards": cards,
                    "trajectory": {
                        "observed_stages": [stage for stage in TRAJECTORY_STAGE_ORDER if stage in stages],
                        "unobserved_stages": [stage for stage in TRAJECTORY_STAGE_ORDER if stage not in stages],
                        "coverage": round(len(stages) / len(TRAJECTORY_STAGE_ORDER), 4),
                    },
                    "error_evidence": {
                        "form": dict(sorted(form_counts.items())),
                        "concept": dict(sorted(concept_counts.items())),
                    },
                    "learning_credit": {
                        "total": ledger["totals"]["learning"],
                        "accepted_receipts": len(ledger["accepted"]),
                        "ignored_receipts": len(ledger["ignored"]),
                        "reversals": sum(item.get("reversal_of") is not None for item in ledger["accepted"]),
                        "evidence_derived": True,
                        "reversible": True,
                        "basis": "schema_validated_local_attestation",
                        "independent_verification": False,
                        "pedagogical_proof": False,
                    },
                    "xp": ledger["totals"]["learning"],
                    "xp_policy": "evidence_derived_reversible_no_vanity_rewards",
                    "uncertainty_preserved": True,
                    "legacy_migration": "safe_uncredited_projection_only",
                },
                "truth_state": "private_observation_not_pedagogical_proof",
            },
        }

    @staticmethod
    def _serve_lesson_selection(
        plan: Mapping[str, Any], selection: Mapping[str, Any]
    ) -> Dict[str, Any]:
        """Attach a reviewed strategy only to its declared lesson stages."""

        served = copy.deepcopy(dict(plan))
        change = selection.get("teaching_change")
        if not isinstance(change, Mapping):
            return served
        targets = set(change.get("target_stage_ids", []))
        for stage in served.get("stages", []):
            if stage.get("stage_id") not in targets:
                continue
            stage["adaptation"] = {
                "schema_version": "hapa.language.served-lesson-adaptation.v1",
                "proposal_id": selection.get("proposal_id"),
                "aggregate_id": selection.get("aggregate_id"),
                "aggregate_version": selection.get("aggregate_version"),
                "teaching_strategy_code": change.get("teaching_strategy_code"),
                "expected_effect_code": change.get("expected_effect_code"),
                "truth_state": "reviewed_candidate_strategy_not_proven_better",
            }
        return served

    def lesson_start(self, command: Mapping[str, Any], idempotency_key: str) -> Dict[str, Any]:
        if set(command) - {"card_id", "learner_id", "lesson_id"}:
            raise ServiceError("invalid_request", "lesson start request contains unknown fields", 400)
        code = self._code(command.get("card_id"))
        learner = self._text(command.get("learner_id", "learner:local"), "learner_id")
        replay = self._replay("lesson.started", idempotency_key, command)
        if replay is not None:
            replay["lesson"] = replay.pop("state")
            return replay
        lesson_id = command.get("lesson_id") or (
            "lesson:" + str(uuid.uuid5(uuid.NAMESPACE_URL, "lesson:" + idempotency_key))
        )
        lesson_id = self._lesson_identifier(lesson_id)
        if self.storage.projection("private", lesson_id) is not None:
            raise ServiceError("lesson_exists", "lesson identifier is already in use", 409)
        card = self._cards[code]
        try:
            plan = build_lesson_plan(card)
        except ContractError as exc:
            raise ServiceError("invalid_lesson_plan", "candidate Card lesson plan is invalid", 503) from exc
        selection = self._eligible_lesson_selection(
            code, str(card["identity"]["version"]), learner
        )
        plan = self._serve_lesson_selection(plan, selection)
        lesson_selection = copy.deepcopy(selection)
        lesson_selection.pop("candidate_code", None)
        started_at = utc_now()
        state = {
            "lesson_id": lesson_id,
            "learner_id": learner,
            "candidate_code": code,
            "card_id": card["identity"]["global_id"],
            "lesson_version": selection["version"],
            "baseline_lesson_version": selection["baseline_available"],
            "lesson_selection": lesson_selection,
            "status": "active",
            "step_index": 0,
            "current_stage_id": LESSON_STAGE_IDS[0],
            "sequence": copy.deepcopy(plan["sequence"]),
            "stages": copy.deepcopy(plan["stages"]),
            "source_sequence": copy.deepcopy(plan["source_sequence"]),
            "lesson_plan_schema": plan["schema_version"],
            "duration_minutes": plan["duration_minutes"],
            "estimated_seconds": plan["estimated_seconds"],
            "target_languages": copy.deepcopy(plan["target_languages"]),
            "pivot_language": plan["pivot_language"],
            "english_required": plan["english_required"],
            "response_language_policy": plan["response_language_policy"],
            "capability_requirements": {
                "network": plan["network_required"],
                "camera": plan["camera_required"],
                "microphone": plan["microphone_required"],
            },
            "stage_trace": [],
            "dimensions": initial_dimension_state(),
            "dimension_aliases": copy.deepcopy(plan["dimension_aliases"]),
            "error_summary": {"form": {}, "concept": {}},
            "evidence_status": "not_observed",
            "review_policy": copy.deepcopy(plan["review_policy"]),
            "started_at": started_at,
            "privacy_class": "private_learner",
            "export_class": "never",
            "custody": "local_private_append_only_trace",
            "truth_state": "candidate_not_accepted_for_teaching",
            "pedagogy_status": plan["pedagogy_status"],
            "evidence_boundary": plan["evidence_boundary"],
        }
        result = self._mutate(
            "lesson.started",
            idempotency_key,
            lesson_id,
            "lesson",
            state,
            actor_id=learner,
            idempotency_payload=command,
            expected_object_version=0,
        )
        result["lesson"] = result.pop("state")
        return result

    @staticmethod
    def _lesson_identifier(value: Any) -> str:
        if not isinstance(value, str) or not LESSON_ID_PATTERN.fullmatch(value):
            raise ServiceError(
                "invalid_request",
                "lesson_id must use 1-160 safe characters",
                400,
            )
        return value

    def _lesson(self, lesson_id: Any) -> Tuple[str, Dict[str, Any], Dict[str, Any]]:
        identifier = self._lesson_identifier(lesson_id)
        row = self.storage.projection("private", identifier)
        if row is None or row.get("object_type") != "lesson":
            raise ServiceError("lesson_not_found", "lesson was not found", 404)
        return identifier, copy.deepcopy(row["state"]), row

    def lesson(self, lesson_id: Any) -> Dict[str, Any]:
        """Return a saved private lesson projection and deterministic resume cursor."""

        _identifier, state, row = self._lesson(lesson_id)
        sequence = state.get("sequence", [])
        index = state.get("step_index", 0)
        if not isinstance(sequence, list) or not isinstance(index, int) or isinstance(index, bool):
            raise ServiceError("lesson_state_invalid", "saved lesson cannot be resumed", 409)
        remaining = copy.deepcopy(sequence[index:]) if 0 <= index <= len(sequence) else []
        active = state.get("status") == "active"
        return {
            "ok": True,
            "lesson": state,
            "resume": {
                "expected_version": int(row["object_version"]),
                "status": state.get("status"),
                "step_index": index,
                "next_stage_id": remaining[0] if remaining else None,
                "remaining_stage_ids": remaining,
                "can_step": active and bool(remaining),
                "can_complete": active and not remaining,
                "degraded_mode": "text_keyboard_or_nonverbal",
            },
        }

    @staticmethod
    def _expected_version(command: Mapping[str, Any], row: Mapping[str, Any]) -> None:
        expected = command.get("expected_version")
        if expected is not None and (
            isinstance(expected, bool) or not isinstance(expected, int) or expected < 1
        ):
            raise ServiceError("invalid_request", "expected_version must be a positive integer", 400)
        if expected is not None and expected != row.get("object_version"):
            raise ServiceError("stale_version", "stored version has changed", 409)

    def lesson_step(self, command: Mapping[str, Any], idempotency_key: str) -> Dict[str, Any]:
        if set(command) - {"lesson_id", "step", "expected_version", "observation"}:
            raise ServiceError("invalid_request", "lesson step request contains unknown fields", 400)
        replay = self._replay("lesson.step_recorded", idempotency_key, command)
        if replay is not None:
            replay["lesson"] = replay.pop("state")
            return replay
        lesson_id, state, row = self._lesson(command.get("lesson_id"))
        self._expected_version(command, row)
        if state.get("status") != "active":
            raise ServiceError("lesson_not_active", "lesson is not active", 409)
        sequence = state.get("sequence", [])
        index = int(state.get("step_index", 0))
        requested = command.get("step")
        if requested is not None and not isinstance(requested, str):
            raise ServiceError("invalid_request", "step must be a string", 400)
        if requested is not None and (index >= len(sequence) or requested != sequence[index]):
            raise ServiceError("lesson_step_mismatch", "lesson step is out of sequence", 409)
        if index >= len(sequence):
            raise ServiceError("lesson_sequence_complete", "lesson has no remaining stage", 409)
        try:
            observation = normalize_lesson_observation(
                str(sequence[index]), command.get("observation")
            )
        except ContractError as exc:
            raise ServiceError(
                "invalid_lesson_observation",
                "lesson observation does not match the bounded evidence contract",
                400,
            ) from exc
        try:
            state = advance_lesson_state(state, observation, utc_now())
        except ContractError as exc:
            raise ServiceError("lesson_state_invalid", "saved lesson cannot advance", 409) from exc
        result = self._mutate(
            "lesson.step_recorded",
            idempotency_key,
            lesson_id,
            "lesson",
            state,
            actor_id=state["learner_id"],
            idempotency_payload=command,
            expected_object_version=int(row["object_version"]),
        )
        result["lesson"] = result.pop("state")
        return result

    def lesson_complete(self, command: Mapping[str, Any], idempotency_key: str) -> Dict[str, Any]:
        if set(command) - {"lesson_id", "expected_version"}:
            raise ServiceError("invalid_request", "lesson completion request contains unknown fields", 400)
        replay = self._replay("lesson.completed", idempotency_key, command)
        if replay is not None:
            replay["lesson"] = replay.pop("state")
            return replay
        lesson_id, state, row = self._lesson(command.get("lesson_id"))
        self._expected_version(command, row)
        if not isinstance(state, Mapping):
            raise ServiceError(
                "lesson_state_invalid", "saved lesson cannot complete", 409
            )
        if state.get("status") != "active":
            raise ServiceError("lesson_not_active", "lesson is not active", 409)
        if state.get("step_index") != len(LESSON_STAGE_IDS):
            raise ServiceError(
                "lesson_incomplete",
                "all lesson stages must be traversed before completion",
                409,
            )
        try:
            summary = completion_summary(state)
        except ContractError as exc:
            raise ServiceError("lesson_state_invalid", "saved lesson cannot complete", 409) from exc
        delay = int(state.get("review_policy", {}).get("after_days", 2))
        now = datetime.now(timezone.utc)
        completed_at = now.isoformat(timespec="milliseconds").replace("+00:00", "Z")
        due_at = (now + timedelta(days=delay)).isoformat(timespec="milliseconds").replace("+00:00", "Z")
        state.update(
            {
                "status": "completed",
                "completed_at": completed_at,
                "review_due_at": due_at,
                "completion_quality": summary["completion_quality"],
                "completion_summary": summary,
                "evidence_status": summary["completion_quality"],
                "delayed_review": {
                    "status": "scheduled",
                    "due_at": due_at,
                    "after_days": delay,
                    "dimensions": list(LESSON_DIMENSIONS),
                    "mastery_claimed": False,
                },
            }
        )
        result = self._mutate(
            "lesson.completed",
            idempotency_key,
            lesson_id,
            "lesson",
            state,
            actor_id=state["learner_id"],
            idempotency_payload=command,
            expected_object_version=int(row["object_version"]),
        )
        result["lesson"] = result.pop("state")
        return result

    @staticmethod
    def _practice_credit(
        practice_id: str,
        idempotency_key: str,
        mastery: Mapping[str, Mapping[str, Any]],
        attempt: Mapping[str, Any],
    ) -> Tuple[Dict[str, Any], Dict[str, Any]]:
        reasons: List[str] = []
        if attempt.get("response_present") is not True:
            reasons.append("no_coded_response")
        if attempt.get("outcome") not in {"partial", "successful"}:
            reasons.append("outcome_not_creditable")
        for name in CORE_MASTERY_DIMENSIONS:
            row = mastery[name]
            if row.get("observed") is not True:
                reasons.append("core_dimension_unobserved")
            elif row.get("evidence_source") not in CREDIT_ELIGIBLE_ATTESTATION_SOURCES:
                reasons.append("source_not_verifiable")
            elif float(row.get("evidence_strength", 0)) <= 0:
                reasons.append("evidence_strength_zero")
        delta = 0.0
        if not reasons:
            dimensions = ("recognition", "production", "conceptual_interpretation")
            evidence_value = sum(
                float(mastery[name]["value"]) * float(mastery[name]["evidence_strength"])
                for name in dimensions
            ) / len(dimensions)
            outcome_factor = 1.0 if attempt["outcome"] == "successful" else 0.5
            delta = round(evidence_value * 10.0 * outcome_factor, 4)
            if delta <= 0:
                reasons.append("evidence_value_zero")
                delta = 0.0
        credit_event_id = "credit:" + str(uuid.uuid5(uuid.NAMESPACE_URL, "practice-credit:" + idempotency_key))
        credit_event = {
            "event_id": credit_event_id,
            "idempotency_key": "practice-credit:" + idempotency_key,
            "kind": "learning",
            "delta": delta,
            "evidence_ids": [practice_id],
            "reversal_of": None,
            "verified": delta > 0,
            "in_scope": True,
        }
        receipt = {
            "schema_version": "hapa.language.learning-credit-receipt.v1",
            "credit_event_id": credit_event_id,
            "status": "accepted" if delta > 0 else "zero_credit",
            "delta": delta,
            "reason_codes": sorted(set(reasons)) if reasons else ["schema_validated_creditable_attestation"],
            "policy": "evidence_derived_reversible_no_vanity_rewards",
            "reversible": delta > 0,
            "basis": "schema_validated_local_attestation",
            "independent_verification": False,
            "pedagogical_proof": False,
        }
        return credit_event, receipt

    def _record_practice(self, command: Mapping[str, Any], idempotency_key: str) -> Dict[str, Any]:
        allowed = {
            "action", "card_id", "learner_id", "lesson_id", "expected_lesson_version",
            "stage", "attempt", "mastery", "feedback", "form_errors", "concept_errors",
            "private_evidence", "consent", "retention",
        }
        if set(command) - allowed:
            raise ServiceError("invalid_practice_evidence", "practice evidence is invalid", 400)
        replay = self._replay("practice.recorded", idempotency_key, command)
        if replay is not None:
            replay["practice"] = self._safe_practice_state(replay.pop("state"))
            return replay

        lesson_id = command.get("lesson_id")
        lesson_state: Optional[Dict[str, Any]] = None
        lesson_row: Optional[Dict[str, Any]] = None
        if lesson_id is not None:
            lesson_id, lesson_state, lesson_row = self._lesson(lesson_id)
            expected = command.get("expected_lesson_version")
            if expected is not None and (
                isinstance(expected, bool) or not isinstance(expected, int) or expected < 1
            ):
                raise ServiceError("invalid_practice_evidence", "practice evidence is invalid", 400)
            if expected is not None and expected != lesson_row.get("object_version"):
                raise ServiceError("stale_version", "stored version has changed", 409)

        supplied_card = command.get("card_id")
        if lesson_state is not None:
            code = str(lesson_state["candidate_code"])
            if supplied_card is not None and self._code(supplied_card) != code:
                raise ServiceError("practice_reference_mismatch", "practice references do not match", 409)
        else:
            code = self._code(supplied_card)
        supplied_learner = command.get("learner_id")
        if lesson_state is not None:
            learner = self._text(lesson_state["learner_id"], "learner_id")
            if supplied_learner is not None and self._text(supplied_learner, "learner_id") != learner:
                raise ServiceError("practice_reference_mismatch", "practice references do not match", 409)
        else:
            learner = self._text(supplied_learner or "learner:local", "learner_id")

        stage = self._canonical_practice_stage(command.get("stage"))
        mastery = self._normalize_practice_mastery(command.get("mastery"), event_stage=stage)
        observed_count = sum(mastery[name].get("observed") is True for name in CORE_MASTERY_DIMENSIONS)
        raw_attempt = command.get("attempt")
        if raw_attempt is None:
            attempt = {
                "cue_id": stage,
                "response_mode": "mixed" if observed_count else "none",
                "response_present": observed_count > 0,
                "intervention": {"kind": "none", "applied": False},
                "outcome": "successful" if observed_count == len(CORE_MASTERY_DIMENSIONS) else ("partial" if observed_count else "not_observed"),
            }
        elif isinstance(raw_attempt, Mapping):
            attempt = copy.deepcopy(dict(raw_attempt))
        else:
            raise ServiceError("invalid_practice_evidence", "practice evidence is invalid", 400)
        if command.get("feedback") is not None and (
            "form_errors" in command or "concept_errors" in command
        ):
            raise ServiceError("invalid_practice_evidence", "practice evidence is invalid", 400)
        if command.get("feedback") is None:
            feedback = {
                "codes": [],
                "form_errors": copy.deepcopy(command.get("form_errors", [])),
                "concept_errors": copy.deepcopy(command.get("concept_errors", [])),
            }
        elif isinstance(command.get("feedback"), Mapping):
            feedback = copy.deepcopy(dict(command["feedback"]))
        else:
            raise ServiceError("invalid_practice_evidence", "practice evidence is invalid", 400)
        private_evidence = command.get("private_evidence", {})
        if not isinstance(private_evidence, Mapping):
            raise ServiceError("invalid_practice_evidence", "practice evidence is invalid", 400)
        card = self._cards[code]
        lesson_version = (
            lesson_state["lesson_version"]
            if lesson_state is not None
            else card["identity"]["version"]
        )
        active_aggregate_consent = self._active_learning_consent(
            learner, str(card["identity"]["global_id"]), str(lesson_version)
        )
        consent = command.get("consent")
        if consent is None:
            aggregate_record = (
                {
                    "allowed": True,
                    "scope": ["lesson-effectiveness"],
                    "recorded_at": active_aggregate_consent["recorded_at"],
                    "revoked_at": None,
                }
                if active_aggregate_consent is not None
                else {"allowed": False, "scope": [], "recorded_at": None, "revoked_at": None}
            )
            consent = {
                "contribution": {"allowed": False, "scope": [], "recorded_at": None, "revoked_at": None},
                "aggregate_research": aggregate_record,
            }
        elif (
            isinstance(consent, Mapping)
            and isinstance(consent.get("aggregate_research"), Mapping)
            and consent["aggregate_research"].get("allowed") is True
            and active_aggregate_consent is None
        ):
            raise ServiceError(
                "aggregate_consent_required",
                "separate active aggregate-research consent is required",
                409,
            )
        retention = command.get(
            "retention",
            {"policy": "local_until_deleted", "delete_after": None, "withdrawal_state": "active"},
        )
        practice_id = "practice:" + str(uuid.uuid5(uuid.NAMESPACE_URL, "practice:" + idempotency_key))
        canonical_event = {
            "schema_version": LEARNER_EVENT_SCHEMA,
            "event_id": practice_id,
            "learner_id": learner,
            "card_id": card["identity"]["global_id"],
            "lesson_id": lesson_id,
            "lesson_version": lesson_version,
            "stage": stage,
            "observed_at": utc_now(),
            "attempt": attempt,
            "feedback": feedback,
            "mastery": mastery,
            "private_evidence": copy.deepcopy(dict(private_evidence)),
            "consent": copy.deepcopy(consent),
            "retention": copy.deepcopy(retention),
            "privacy_class": "private_learner",
            "export_class": "never",
            "extensions": {},
        }
        try:
            evidence = validate_learner_event(canonical_event)
        except ContractError as exc:
            raise ServiceError("invalid_practice_evidence", "practice evidence is invalid", 400) from exc
        credit_event, credit_receipt = self._practice_credit(
            practice_id, idempotency_key, evidence["mastery"], evidence["attempt"]
        )
        profile = self.storage.projection("private", self._profile_id(learner))
        state = {
            "schema_version": evidence["schema_version"],
            "record_type": "practice_evidence",
            "practice_id": practice_id,
            "event_id": evidence["event_id"],
            "learner_id": evidence["learner_id"],
            "learner_ref_status": "local_profile" if profile is not None else "local_unprofiled",
            "candidate_code": code,
            "card_id": evidence["card_id"],
            "lesson_id": evidence["lesson_id"],
            "lesson_version": evidence["lesson_version"],
            "stage": evidence["stage"],
            "attempt": evidence["attempt"],
            "feedback": evidence["feedback"],
            "mastery": evidence["mastery"],
            "private_evidence": evidence["private_evidence"],
            "consent": evidence["consent"],
            "aggregate_consent_epoch": (
                active_aggregate_consent.get("epoch")
                if active_aggregate_consent is not None
                and evidence["consent"]["aggregate_research"]["allowed"] is True
                else None
            ),
            "retention": evidence["retention"],
            "credit_event": credit_event,
            "credit_receipt": credit_receipt,
            "credit_status": credit_receipt["status"],
            "credit_delta": credit_receipt["delta"],
            "observed_at": evidence["observed_at"],
            "recorded_at": evidence["observed_at"],
            "privacy_class": evidence["privacy_class"],
            "export_class": evidence["export_class"],
            "truth_state": "private_observation_not_pedagogical_proof",
            "extensions": evidence["extensions"],
        }
        result = self._mutate(
            "practice.recorded", idempotency_key, practice_id, "practice", state,
            actor_id=learner, idempotency_payload=command, expected_object_version=0,
        )
        result["practice"] = self._safe_practice_state(result.pop("state"))
        return result

    def _reverse_practice_credit(self, command: Mapping[str, Any], idempotency_key: str) -> Dict[str, Any]:
        allowed = {"action", "reversal_of", "learner_id", "reason_code", "expected_credit_version"}
        if set(command) - allowed:
            raise ServiceError("invalid_practice_reversal", "practice credit reversal is invalid", 400)
        replay = self._replay("practice.credit_reversed", idempotency_key, command)
        if replay is not None:
            replay["practice"] = self._safe_practice_state(replay.pop("state"))
            return replay
        reversal_of = command.get("reversal_of")
        reason_code = command.get("reason_code")
        if not isinstance(reversal_of, str) or not reversal_of or not isinstance(reason_code, str) or not re.fullmatch(r"[a-z][a-z0-9_.:-]{0,63}", reason_code):
            raise ServiceError("invalid_practice_reversal", "practice credit reversal is invalid", 400)
        original = next(
            (
                item for item in self._latest_states("practice")
                if item.get("practice_id") == reversal_of
                or item.get("credit_event", {}).get("event_id") == reversal_of
            ),
            None,
        )
        if original is None:
            raise ServiceError("practice_credit_not_found", "practice credit was not found", 404)
        original_credit = original.get("credit_event", {})
        if original_credit.get("delta", 0) <= 0 or original.get("credit_status") != "accepted":
            raise ServiceError("practice_credit_not_reversible", "practice credit is not reversible", 409)
        learner = self._text(command.get("learner_id", original.get("learner_id")), "learner_id")
        if learner != original.get("learner_id"):
            raise ServiceError("practice_reference_mismatch", "practice references do not match", 409)
        original_row = self.storage.projection("private", str(original["practice_id"]))
        expected = command.get("expected_credit_version")
        if expected is not None and (
            isinstance(expected, bool) or not isinstance(expected, int) or expected < 1
        ):
            raise ServiceError("invalid_practice_reversal", "practice credit reversal is invalid", 400)
        if expected is not None and (original_row is None or expected != original_row.get("object_version")):
            raise ServiceError("stale_version", "stored version has changed", 409)
        reversal_id = "practice-credit-reversal:" + str(original_credit["event_id"])
        if self.storage.projection("private", reversal_id) is not None:
            raise ServiceError("practice_credit_already_reversed", "practice credit was already reversed", 409)
        credit_event = {
            "event_id": "credit-reversal:" + str(uuid.uuid5(uuid.NAMESPACE_URL, "practice-credit-reversal:" + idempotency_key)),
            "idempotency_key": "practice-credit-reversal:" + idempotency_key,
            "kind": "learning",
            "delta": -float(original_credit["delta"]),
            "evidence_ids": ["reversal:" + str(original["practice_id"])],
            "reversal_of": original_credit["event_id"],
            "verified": True,
            "in_scope": True,
        }
        state = {
            "schema_version": "hapa.language.learning-credit-reversal.v1",
            "record_type": "credit_reversal",
            "reversal_id": reversal_id,
            "reversal_of": original_credit["event_id"],
            "practice_id": original["practice_id"],
            "learner_id": learner,
            "candidate_code": original["candidate_code"],
            "card_id": original["card_id"],
            "lesson_id": original.get("lesson_id"),
            "reason_code": reason_code,
            "credit_event": credit_event,
            "credit_receipt": {
                "schema_version": "hapa.language.learning-credit-receipt.v1",
                "credit_event_id": credit_event["event_id"],
                "status": "reversed",
                "delta": credit_event["delta"],
                "reason_codes": [reason_code],
                "policy": "exact_one_time_inverse",
                "reversible": False,
                "basis": "reversal_of_schema_validated_local_attestation",
                "independent_verification": False,
                "pedagogical_proof": False,
            },
            "credit_status": "reversed",
            "credit_delta": credit_event["delta"],
            "recorded_at": utc_now(),
            "privacy_class": "private_learner",
            "export_class": "never",
        }
        result = self._mutate(
            "practice.credit_reversed", idempotency_key, reversal_id, "practice_credit", state,
            actor_id=learner, idempotency_payload=command, expected_object_version=0,
        )
        result["practice"] = self._safe_practice_state(result.pop("state"))
        return result

    def practice(self, command: Mapping[str, Any], idempotency_key: str) -> Dict[str, Any]:
        if not isinstance(command, Mapping):
            raise ServiceError("invalid_practice_evidence", "practice evidence is invalid", 400)
        action = command.get("action", "record")
        if action == "record":
            return self._record_practice(command, idempotency_key)
        if action == "reverse_credit":
            return self._reverse_practice_credit(command, idempotency_key)
        raise ServiceError("invalid_practice_action", "practice action is unsupported", 400)

    @staticmethod
    def _learning_authority(
        command: Mapping[str, Any],
        *,
        scope: str,
        roles: set,
        subject_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        authority = command.get("authority")
        if not isinstance(authority, Mapping) or set(authority) != {
            "actor_id", "role", "scopes", "status"
        }:
            raise ServiceError(
                "operation_authority_required",
                "explicit operation authority is required",
                403,
            )
        actor_id = authority.get("actor_id")
        role = authority.get("role")
        scopes = authority.get("scopes")
        if (
            not isinstance(actor_id, str)
            or not actor_id.strip()
            or role not in roles
            or not isinstance(scopes, list)
            or any(not isinstance(item, str) for item in scopes)
            or scope not in scopes
            or authority.get("status") != "declared_not_verified"
            or (subject_id is not None and actor_id.strip() != subject_id)
        ):
            raise ServiceError(
                "operation_authority_denied",
                "operation authority does not permit this action",
                403,
            )
        return {
            "actor_id": actor_id.strip(),
            "role": str(role),
            "scope": scope,
            "status": "declared_not_verified",
        }

    @staticmethod
    def _expected_learning_version(value: Any, field: str) -> int:
        if isinstance(value, bool) or not isinstance(value, int) or value < 0:
            raise ServiceError(
                "invalid_request", "%s must be a non-negative integer" % field, 400
            )
        return value

    def learning_consent(
        self, command: Mapping[str, Any], idempotency_key: str
    ) -> Dict[str, Any]:
        allowed_fields = {
            "learner_id", "card_id", "lesson_version", "allowed",
            "expected_version", "authority",
        }
        if not isinstance(command, Mapping) or set(command) - allowed_fields:
            raise ServiceError("invalid_learning_consent", "learning consent request is invalid", 400)
        learner_id = self._text(command.get("learner_id"), "learner_id")
        code = self._code(command.get("card_id"))
        card_id = str(self._cards[code]["identity"]["global_id"])
        lesson_version = self._text(command.get("lesson_version"), "lesson_version")
        allowed = command.get("allowed")
        if not isinstance(allowed, bool):
            raise ServiceError("invalid_learning_consent", "allowed must be a boolean", 400)
        authority = self._learning_authority(
            command,
            scope="aggregate_research.consent",
            roles={"learner"},
            subject_id=learner_id,
        )
        expected = self._expected_learning_version(
            command.get("expected_version"), "expected_version"
        )
        replay = self._replay("learning.aggregate_consent_changed", idempotency_key, command)
        if replay is not None:
            replay["consent"] = replay.pop("state")
            return replay
        consent_id = self._learning_consent_id(learner_id, card_id, lesson_version)
        row = self.storage.projection("private", consent_id)
        current_epoch = int(row["state"].get("epoch", 0)) if row is not None else 0
        decided_at = utc_now()
        state = {
            "schema_version": LEARNING_CONSENT_SCHEMA,
            "consent_id": consent_id,
            "learner_id": learner_id,
            "candidate_code": code,
            "card_id": card_id,
            "lesson_version": lesson_version,
            "purpose": "aggregate_research",
            "scope": ["lesson-effectiveness"],
            "allowed": allowed,
            "status": "active" if allowed else "revoked",
            "epoch": current_epoch + 1,
            "recorded_at": decided_at,
            "revoked_at": None if allowed else decided_at,
            "authority": authority,
            "privacy_class": "local_private",
            "export_class": "never",
        }
        result = self._mutate(
            "learning.aggregate_consent_changed",
            idempotency_key,
            consent_id,
            LEARNING_CONSENT_OBJECT_TYPE,
            state,
            actor_id=learner_id,
            idempotency_payload=command,
            expected_object_version=expected,
        )
        result["consent"] = result.pop("state")
        return result

    def _aggregate_identity(
        self, card_value: Any, lesson_version_value: Any
    ) -> Tuple[str, str, str, str]:
        code = self._code(card_value)
        card_id = str(self._cards[code]["identity"]["global_id"])
        lesson_version = self._text(lesson_version_value, "lesson_version")
        aggregate_id = self._learning_object_id(
            "lesson-effectiveness", card_id, lesson_version
        )
        return aggregate_id, code, card_id, lesson_version

    def _aggregate_withdrawals(self, aggregate_id: str) -> set:
        return {
            str(state.get("learner_id"))
            for state in self._latest_states(LEARNING_WITHDRAWAL_OBJECT_TYPE)
            if state.get("aggregate_id") == aggregate_id
            and state.get("withdrawal_state") in {"withdrawn", "deleted"}
        }

    def _eligible_aggregate_events(
        self, aggregate_id: str, card_id: str, lesson_version: str
    ) -> Tuple[List[Dict[str, Any]], List[str], List[str]]:
        withdrawn = self._aggregate_withdrawals(aggregate_id)
        selected: Dict[str, Tuple[str, str, Dict[str, Any]]] = {}
        exclusion_codes = set()
        for state in self._latest_states("practice"):
            if state.get("card_id") != card_id or state.get("lesson_version") != lesson_version:
                continue
            learner_id = state.get("learner_id")
            event_id = state.get("event_id") or state.get("practice_id")
            if not isinstance(learner_id, str) or not isinstance(event_id, str):
                exclusion_codes.add("invalid_private_record")
                continue
            if learner_id in withdrawn:
                exclusion_codes.add("withdrawn_or_deleted")
                continue
            retention = state.get("retention")
            if not isinstance(retention, Mapping) or retention.get("withdrawal_state") != "active":
                exclusion_codes.add("withdrawn_or_deleted")
                continue
            embedded = state.get("consent", {}).get("aggregate_research", {})
            active = self._active_learning_consent(learner_id, card_id, lesson_version)
            if (
                active is None
                or embedded.get("allowed") is not True
                or embedded.get("revoked_at") is not None
                or "lesson-effectiveness" not in embedded.get("scope", [])
                or state.get("aggregate_consent_epoch") != active.get("epoch")
            ):
                exclusion_codes.add("missing_or_revoked_consent")
                continue
            event = {
                field: copy.deepcopy(state.get(field)) for field in LEARNER_EVENT_FIELDS
            }
            try:
                validated = validate_learner_event(event)
            except ContractError:
                exclusion_codes.add("invalid_practice_v2")
                continue
            ordering = (str(validated["observed_at"]), str(validated["event_id"]))
            prior = selected.get(learner_id)
            if prior is None or ordering > prior[:2]:
                selected[learner_id] = (ordering[0], ordering[1], validated)
        events = [selected[key][2] for key in sorted(selected)]
        return (
            events,
            [event["event_id"] for event in events],
            sorted(exclusion_codes),
        )

    def _append_learning_aggregate(
        self,
        *,
        event_type: str,
        aggregate_id: str,
        expected_version: int,
        state: Mapping[str, Any],
        idempotency_key: str,
        request: Mapping[str, Any],
    ) -> Dict[str, Any]:
        key = self._validated_idempotency_key(idempotency_key)
        event_id = "urn:hapa:language:event:" + str(
            uuid.uuid5(uuid.NAMESPACE_URL, "hapa-language:%s:%s" % (event_type, key))
        )
        request_digest = sha256_hex(json.dumps(
            dict(request), ensure_ascii=False, allow_nan=False,
            separators=(",", ":"), sort_keys=True,
        ))
        with self._mutation_operation_lock():
            events = self.storage.events("public")
            existing = next((item for item in events if item.get("event_id") == event_id), None)
            if existing is not None:
                if existing.get("payload", {}).get("request_digest") != request_digest:
                    raise ServiceError(
                        "idempotency_conflict",
                        "idempotency key was already used for a different request",
                        409,
                    )
                prior = existing.get("payload", {}).get("projection", {}).get("state", {})
                return {
                    "ok": True,
                    "receipt": dict(existing.get("receipt", {}), **{
                        "event_id": event_id,
                        "digest": existing.get("digest"),
                        "partition": "public",
                        "accepted": True,
                        "idempotent": True,
                        "operation": event_type,
                    }),
                    "aggregate": copy.deepcopy(dict(prior)),
                }
            current = self.storage.projection("public", aggregate_id)
            actual = 0 if current is None else int(current["object_version"])
            if actual != expected_version:
                raise ServiceError("stale_version", "stored aggregate version has changed", 409)
            version = actual + 1
            next_state = copy.deepcopy(dict(state))
            next_state["version"] = version
            projection_operation = "upsert"
            payload = {
                "schema_version": LEARNING_AGGREGATE_SCHEMA,
                "kind": "consented_aggregate",
                "consent": {"allowed": True, "cohort_safe": True},
                "request_digest": request_digest,
                "projection": {
                    "object_id": aggregate_id,
                    "object_type": LEARNING_AGGREGATE_OBJECT_TYPE,
                    "version": version,
                    "operation": projection_operation,
                    "state": next_state,
                },
            }
            if scan_public_payload(payload):
                raise ServiceError(
                    "aggregate_boundary_violation",
                    "aggregate publication contains prohibited private data",
                    409,
                )
            feed_events = self.storage.events(
                "public", feed_id=LEARNING_AGGREGATE_FEED
            )
            previous = feed_events[-1]["digest"] if feed_events else GENESIS_DIGEST
            try:
                event = create_event(
                    event_type=event_type,
                    aggregate_id=aggregate_id,
                    aggregate_type=LEARNING_AGGREGATE_OBJECT_TYPE,
                    aggregate_version=version,
                    feed_id=LEARNING_AGGREGATE_FEED,
                    feed_sequence=len(feed_events),
                    previous_digest=previous,
                    actor_id="local-aggregate-controller",
                    payload=payload,
                    privacy_class="aggregate_research",
                    export_class="consented_aggregate",
                    event_id=event_id,
                    signer=self._identity_signer,
                )
            except IdentitySidecarError as exc:
                raise ServiceError(
                    "signing_identity_unavailable",
                    "aggregate publication requires an available signing identity",
                    503,
                ) from exc
            try:
                appended = self.storage.append_event(
                    "public", event, verifier=self._identity_signer
                )
            except StorageError as exc:
                raise ServiceError("storage_unavailable", "aggregate could not be stored", 503) from exc
            if not appended.accepted or appended.quarantined:
                raise ServiceError("aggregate_conflict", "aggregate publication conflicted with history", 409)
            receipt = appended.as_dict()
            receipt["operation"] = event_type
            return {"ok": True, "receipt": receipt, "aggregate": next_state}

    def _store_aggregate_control(
        self,
        aggregate: Mapping[str, Any],
        source_events: List[Mapping[str, Any]],
        idempotency_key: str,
    ) -> None:
        aggregate_id = str(aggregate["aggregate_id"])
        version = int(aggregate["version"])
        control_id = self._learning_object_id("aggregate-control", aggregate_id)
        internal_key = "learning.control." + sha256_hex(idempotency_key)[:48]
        state = {
            "aggregate_id": aggregate_id,
            "public_version": version,
            "status": aggregate.get("status"),
            "source_event_ids": sorted(str(item["event_id"]) for item in source_events),
            "source_learner_ids": sorted(str(item["learner_id"]) for item in source_events),
            "recorded_at": utc_now(),
            "privacy_class": "local_private",
            "export_class": "never",
        }
        self._mutate(
            "learning.aggregate_control_recorded",
            internal_key,
            control_id,
            LEARNING_AGGREGATE_CONTROL_OBJECT_TYPE,
            state,
            idempotency_payload={
                "aggregate_id": aggregate_id,
                "public_version": version,
                "source_event_ids": state["source_event_ids"],
                "status": state["status"],
            },
            expected_object_version=version - 1,
        )

    def learning_aggregate_derive(
        self, command: Mapping[str, Any], idempotency_key: str
    ) -> Dict[str, Any]:
        allowed = {"card_id", "lesson_version", "expected_version", "authority"}
        if not isinstance(command, Mapping) or set(command) - allowed:
            raise ServiceError("invalid_aggregate_request", "aggregate request is invalid", 400)
        authority = self._learning_authority(
            command,
            scope="aggregate_research.derive",
            roles={"researcher"},
        )
        expected = self._expected_learning_version(
            command.get("expected_version"), "expected_version"
        )
        aggregate_id, code, card_id, lesson_version = self._aggregate_identity(
            command.get("card_id"), command.get("lesson_version")
        )
        events, _event_ids, exclusion_codes = self._eligible_aggregate_events(
            aggregate_id, card_id, lesson_version
        )
        try:
            evidence = derive_aggregate_evidence(
                events, minimum_cohort=LEARNING_MINIMUM_COHORT
            )
        except ContractError as exc:
            raise ServiceError(
                "aggregate_not_eligible",
                "at least five distinct actively consented learners are required",
                409,
            ) from exc
        generated_at = utc_now()
        state = {
            "schema_version": LEARNING_AGGREGATE_SCHEMA,
            "aggregate_id": aggregate_id,
            "candidate_code": code,
            "card_id": card_id,
            "lesson_version": lesson_version,
            "status": "active",
            "evidence": evidence,
            "sample_boundary": {
                "unit": "distinct_learner_latest_practice_v2",
                "minimum_cohort": LEARNING_MINIMUM_COHORT,
                "cohort_size": evidence["cohort_size"],
                "same_card_and_lesson_version": True,
            },
            "comparison": "descriptive_baseline_only_no_control_group",
            "uncertainty": "not_estimated",
            "consumed_event_classes": [LEARNER_EVENT_SCHEMA],
            "exclusion_policy_codes": exclusion_codes,
            "truth_labels": {
                "claim_class": "teaching_effectiveness_candidate",
                "linguistic_truth": False,
                "cultural_truth": False,
                "proven_better": False,
                "adaptation_label": "adapted_from_aggregate_evidence",
            },
            "consent": {"allowed": True, "cohort_safe": True},
            "derived_at": generated_at,
            "derivation_authority_role": authority["role"],
            "operation_authority_status": "declared_not_verified",
        }
        result = self._append_learning_aggregate(
            event_type="learning.aggregate_derived",
            aggregate_id=aggregate_id,
            expected_version=expected,
            state=state,
            idempotency_key=idempotency_key,
            request=command,
        )
        self._store_aggregate_control(result["aggregate"], events, idempotency_key)
        if int(result["aggregate"]["version"]) > 1:
            self._invalidate_stale_revisions(
                aggregate_id, int(result["aggregate"]["version"])
            )
        return result

    def _aggregate_control(self, aggregate_id: str) -> Optional[Dict[str, Any]]:
        row = self.storage.projection(
            "private", self._learning_object_id("aggregate-control", aggregate_id)
        )
        if row is None or row.get("object_type") != LEARNING_AGGREGATE_CONTROL_OBJECT_TYPE:
            return None
        return copy.deepcopy(dict(row.get("state", {})))

    def _aggregate_is_current(self, aggregate: Mapping[str, Any]) -> bool:
        if aggregate.get("status") != "active":
            return False
        aggregate_id = aggregate.get("aggregate_id")
        card_id = aggregate.get("card_id")
        lesson_version = aggregate.get("lesson_version")
        if not all(isinstance(item, str) and item for item in (aggregate_id, card_id, lesson_version)):
            return False
        control = self._aggregate_control(str(aggregate_id))
        if control is None or control.get("public_version") != aggregate.get("version"):
            return False
        events, event_ids, _excluded = self._eligible_aggregate_events(
            str(aggregate_id), str(card_id), str(lesson_version)
        )
        return (
            len({str(item["learner_id"]) for item in events}) >= LEARNING_MINIMUM_COHORT
            and sorted(event_ids) == sorted(control.get("source_event_ids", []))
        )

    def _invalidate_stale_revisions(
        self, aggregate_id: str, aggregate_version: int
    ) -> None:
        for state in self._latest_states(LESSON_REVISION_OBJECT_TYPE):
            proposal_id = state.get("proposal_id")
            if (
                state.get("aggregate_id") != aggregate_id
                or state.get("aggregate_version") == aggregate_version
                or state.get("status") in {"rejected", "evidence_invalidated"}
                or not isinstance(proposal_id, str)
            ):
                continue
            row = self.storage.projection("private", proposal_id)
            if row is None:
                continue
            next_state = copy.deepcopy(dict(state))
            next_state["status"] = "evidence_invalidated"
            next_state["accepted_for_later_learners"] = False
            next_state["invalidation"] = {
                "reason_code": "aggregate_version_changed",
                "replacement_aggregate_version": aggregate_version,
                "recorded_at": utc_now(),
            }
            key = "learning.revision.invalidate." + sha256_hex(
                "%s|%d|%s" % (aggregate_id, aggregate_version, proposal_id)
            )[:40]
            self._mutate(
                "learning.lesson_revision_evidence_invalidated",
                key,
                proposal_id,
                LESSON_REVISION_OBJECT_TYPE,
                next_state,
                idempotency_payload={
                    "proposal_id": proposal_id,
                    "aggregate_id": aggregate_id,
                    "replacement_aggregate_version": aggregate_version,
                },
                expected_object_version=int(row["object_version"]),
            )

    def learning_aggregate_withdraw(
        self, command: Mapping[str, Any], idempotency_key: str
    ) -> Dict[str, Any]:
        allowed = {
            "card_id", "lesson_version", "learner_id", "withdrawal_state",
            "reason_code", "expected_version", "authority",
        }
        if not isinstance(command, Mapping) or set(command) - allowed:
            raise ServiceError("invalid_withdrawal", "aggregate withdrawal request is invalid", 400)
        learner_id = self._text(command.get("learner_id"), "learner_id")
        authority = self._learning_authority(
            command,
            scope="aggregate_research.withdraw",
            roles={"learner"},
            subject_id=learner_id,
        )
        withdrawal_state = command.get("withdrawal_state")
        reason_code = command.get("reason_code")
        if withdrawal_state not in {"withdrawn", "deleted"} or not isinstance(reason_code, str) or not re.fullmatch(
            r"[a-z][a-z0-9_.:-]{0,63}", reason_code
        ):
            raise ServiceError("invalid_withdrawal", "aggregate withdrawal request is invalid", 400)
        expected = self._expected_learning_version(
            command.get("expected_version"), "expected_version"
        )
        aggregate_id, code, card_id, lesson_version = self._aggregate_identity(
            command.get("card_id"), command.get("lesson_version")
        )
        public_row = self.storage.projection("public", aggregate_id)
        if public_row is None or public_row.get("object_type") != LEARNING_AGGREGATE_OBJECT_TYPE:
            raise ServiceError("aggregate_not_found", "aggregate was not found", 404)
        if int(public_row["object_version"]) != expected:
            raise ServiceError("stale_version", "stored aggregate version has changed", 409)
        control = self._aggregate_control(aggregate_id)
        if (
            control is None
            or control.get("public_version") != expected
            or learner_id not in control.get("source_learner_ids", [])
        ):
            raise ServiceError(
                "withdrawal_not_applicable",
                "learner evidence is not in the current aggregate source cohort",
                409,
            )
        withdrawal_id = self._learning_object_id(
            "aggregate-withdrawal", aggregate_id, learner_id
        )
        withdrawal_row = self.storage.projection("private", withdrawal_id)
        withdrawal_expected = (
            0 if withdrawal_row is None else int(withdrawal_row["object_version"])
        )
        withdrawal = self._mutate(
            "learning.aggregate_source_withdrawn",
            idempotency_key,
            withdrawal_id,
            LEARNING_WITHDRAWAL_OBJECT_TYPE,
            {
                "aggregate_id": aggregate_id,
                "candidate_code": code,
                "card_id": card_id,
                "lesson_version": lesson_version,
                "learner_id": learner_id,
                "withdrawal_state": withdrawal_state,
                "reason_code": reason_code,
                "authority": authority,
                "recorded_at": utc_now(),
                "privacy_class": "local_private",
                "export_class": "never",
            },
            actor_id=learner_id,
            idempotency_payload=command,
            expected_object_version=withdrawal_expected,
        )
        events, _event_ids, exclusion_codes = self._eligible_aggregate_events(
            aggregate_id, card_id, lesson_version
        )
        distinct = len({str(item["learner_id"]) for item in events})
        generated_at = utc_now()
        if distinct >= LEARNING_MINIMUM_COHORT:
            try:
                evidence = derive_aggregate_evidence(
                    events, minimum_cohort=LEARNING_MINIMUM_COHORT
                )
            except ContractError as exc:
                raise ServiceError("aggregate_recalculation_failed", "aggregate could not be recalculated", 409) from exc
            aggregate_state = {
                "schema_version": LEARNING_AGGREGATE_SCHEMA,
                "aggregate_id": aggregate_id,
                "candidate_code": code,
                "card_id": card_id,
                "lesson_version": lesson_version,
                "status": "active",
                "evidence": evidence,
                "sample_boundary": {
                    "unit": "distinct_learner_latest_practice_v2",
                    "minimum_cohort": LEARNING_MINIMUM_COHORT,
                    "cohort_size": evidence["cohort_size"],
                    "same_card_and_lesson_version": True,
                },
                "comparison": "descriptive_baseline_only_no_control_group",
                "uncertainty": "not_estimated",
                "consumed_event_classes": [LEARNER_EVENT_SCHEMA],
                "exclusion_policy_codes": sorted(set(exclusion_codes + ["withdrawn_or_deleted"])),
                "truth_labels": {
                    "claim_class": "teaching_effectiveness_candidate",
                    "linguistic_truth": False,
                    "cultural_truth": False,
                    "proven_better": False,
                    "adaptation_label": "adapted_from_aggregate_evidence",
                },
                "consent": {"allowed": True, "cohort_safe": True},
                "derived_at": generated_at,
                "derivation_authority_role": "learner_withdrawal_recalculation",
                "operation_authority_status": "declared_not_verified",
            }
            event_type = "learning.aggregate_recalculated"
        else:
            aggregate_state = {
                "schema_version": LEARNING_AGGREGATE_SCHEMA,
                "aggregate_id": aggregate_id,
                "candidate_code": code,
                "card_id": card_id,
                "lesson_version": lesson_version,
                "status": "invalidated",
                "invalidation_reason": "cohort_below_minimum_after_withdrawal",
                "minimum_cohort": LEARNING_MINIMUM_COHORT,
                "evidence": None,
                "consumed_event_classes": [LEARNER_EVENT_SCHEMA],
                "exclusion_policy_codes": ["withdrawn_or_deleted"],
                "truth_labels": {
                    "claim_class": "teaching_effectiveness_candidate_invalidated",
                    "linguistic_truth": False,
                    "cultural_truth": False,
                    "proven_better": False,
                    "adaptation_label": "baseline_only",
                },
                "consent": {"allowed": True, "cohort_safe": True},
                "invalidated_at": generated_at,
                "derivation_authority_role": "learner_withdrawal_invalidation",
                "operation_authority_status": "declared_not_verified",
            }
            event_type = "learning.aggregate_invalidated"
        transition_key = "learning.withdraw.transition." + sha256_hex(idempotency_key)[:40]
        result = self._append_learning_aggregate(
            event_type=event_type,
            aggregate_id=aggregate_id,
            expected_version=expected,
            state=aggregate_state,
            idempotency_key=transition_key,
            request={
                "withdrawal_request_digest": sha256_hex(json.dumps(
                    dict(command), ensure_ascii=False, allow_nan=False,
                    separators=(",", ":"), sort_keys=True,
                )),
                "expected_version": expected,
                "transition": event_type,
            },
        )
        self._store_aggregate_control(result["aggregate"], events, transition_key)
        self._invalidate_stale_revisions(aggregate_id, int(result["aggregate"]["version"]))
        return {
            "ok": True,
            "receipt": withdrawal["receipt"],
            "aggregate_receipt": result["receipt"],
            "withdrawal": {
                "status": withdrawal_state,
                "reason_code": reason_code,
                "aggregate_recalculated": True,
            },
            "aggregate": result["aggregate"],
        }

    @staticmethod
    def _safe_lesson_revision(state: Mapping[str, Any]) -> Dict[str, Any]:
        result = copy.deepcopy(dict(state))
        result.pop("source_learner_ids", None)
        result.pop("source_event_ids", None)
        return result

    def lesson_revision_propose(
        self, command: Mapping[str, Any], idempotency_key: str
    ) -> Dict[str, Any]:
        allowed = {
            "card_id", "lesson_version", "candidate_version", "proposal_id",
            "teaching_change", "expected_aggregate_version", "authority",
        }
        if not isinstance(command, Mapping) or set(command) - allowed:
            raise ServiceError("invalid_lesson_revision", "lesson revision request is invalid", 400)
        authority = self._learning_authority(
            command,
            scope="lesson_revision.propose",
            roles={"teaching_author", "researcher"},
        )
        replay = self._replay(
            "learning.lesson_revision_proposed", idempotency_key, command
        )
        if replay is not None:
            replay["revision"] = self._safe_lesson_revision(replay.pop("state"))
            return replay
        aggregate_id, code, card_id, lesson_version = self._aggregate_identity(
            command.get("card_id"), command.get("lesson_version")
        )
        expected_aggregate = self._expected_learning_version(
            command.get("expected_aggregate_version"), "expected_aggregate_version"
        )
        aggregate_row = self.storage.projection("public", aggregate_id)
        if aggregate_row is None or int(aggregate_row["object_version"]) != expected_aggregate:
            raise ServiceError("stale_version", "stored aggregate version has changed", 409)
        aggregate = copy.deepcopy(dict(aggregate_row["state"]))
        if not self._aggregate_is_current(aggregate):
            raise ServiceError("aggregate_not_current", "aggregate evidence requires recalculation", 409)
        change = command.get("teaching_change")
        if not isinstance(change, Mapping) or set(change) != {
            "teaching_strategy_code", "target_stage_ids", "expected_effect_code"
        }:
            raise ServiceError("invalid_lesson_revision", "teaching change is invalid", 400)
        strategy = change.get("teaching_strategy_code")
        effect = change.get("expected_effect_code")
        stages = change.get("target_stage_ids")
        if (
            not isinstance(strategy, str)
            or not re.fullmatch(r"[a-z][a-z0-9_.:-]{0,63}", strategy)
            or not isinstance(effect, str)
            or not re.fullmatch(r"[a-z][a-z0-9_.:-]{0,63}", effect)
            or not isinstance(stages, list)
            or not stages
            or len(stages) != len(set(stages))
            or any(stage not in LESSON_STAGE_IDS for stage in stages)
            or scan_public_payload(change)
        ):
            raise ServiceError("invalid_lesson_revision", "teaching change is invalid", 400)
        candidate_version = self._text(command.get("candidate_version"), "candidate_version")
        if candidate_version == lesson_version:
            raise ServiceError("invalid_lesson_revision", "candidate version must differ from baseline", 400)
        proposal_id = command.get("proposal_id") or self._learning_object_id(
            "lesson-revision", aggregate_id, candidate_version, idempotency_key
        )
        proposal_id = self._text(proposal_id, "proposal_id")
        try:
            proposal = propose_lesson_revision(
                proposal_id,
                lesson_version,
                candidate_version,
                aggregate["evidence"],
                authority["actor_id"],
            )
        except ContractError as exc:
            raise ServiceError("invalid_lesson_revision", "lesson revision request is invalid", 400) from exc
        control = self._aggregate_control(aggregate_id)
        if control is None:
            raise ServiceError("aggregate_not_current", "aggregate source control is unavailable", 409)
        proposal.update({
            "schema_version": LESSON_REVISION_SCHEMA,
            "candidate_code": code,
            "card_id": card_id,
            "aggregate_id": aggregate_id,
            "aggregate_version": expected_aggregate,
            "teaching_change": copy.deepcopy(dict(change)),
            "source_learner_ids": copy.deepcopy(control["source_learner_ids"]),
            "source_event_ids": copy.deepcopy(control["source_event_ids"]),
            "evidence_summary": {
                "sample_boundary": copy.deepcopy(aggregate["sample_boundary"]),
                "comparison": aggregate["comparison"],
                "uncertainty": aggregate["uncertainty"],
                "consumed_event_classes": copy.deepcopy(aggregate["consumed_event_classes"]),
                "excluded_private_fields": copy.deepcopy(aggregate["evidence"]["excluded_private_fields"]),
            },
            "accepted_for_later_learners": False,
            "truth_labels": copy.deepcopy(aggregate["truth_labels"]),
            "operation_authority_status": "declared_not_verified",
            "created_at": utc_now(),
            "privacy_class": "local_private",
            "export_class": "never",
        })
        result = self._mutate(
            "learning.lesson_revision_proposed",
            idempotency_key,
            proposal_id,
            LESSON_REVISION_OBJECT_TYPE,
            proposal,
            actor_id=authority["actor_id"],
            idempotency_payload=command,
            expected_object_version=0,
        )
        result["revision"] = self._safe_lesson_revision(result.pop("state"))
        return result

    def lesson_revision_review(
        self, command: Mapping[str, Any], idempotency_key: str
    ) -> Dict[str, Any]:
        allowed = {"proposal_id", "decision", "note", "expected_version", "authority"}
        if not isinstance(command, Mapping) or set(command) - allowed:
            raise ServiceError("invalid_lesson_review", "lesson review request is invalid", 400)
        authority = self._learning_authority(
            command,
            scope="lesson_revision.review",
            roles={"teaching_reviewer"},
        )
        replay = self._replay(
            "learning.lesson_revision_reviewed", idempotency_key, command
        )
        if replay is not None:
            replay["revision"] = self._safe_lesson_revision(replay.pop("state"))
            return replay
        proposal_id = self._text(command.get("proposal_id"), "proposal_id")
        row = self.storage.projection("private", proposal_id)
        if row is None or row.get("object_type") != LESSON_REVISION_OBJECT_TYPE:
            raise ServiceError("lesson_revision_not_found", "lesson revision was not found", 404)
        expected = self._expected_learning_version(command.get("expected_version"), "expected_version")
        if expected < 1 or expected != int(row["object_version"]):
            raise ServiceError("stale_version", "stored revision version has changed", 409)
        state = copy.deepcopy(dict(row["state"]))
        aggregate_row = self.storage.projection("public", str(state.get("aggregate_id")))
        if (
            aggregate_row is None
            or int(aggregate_row["object_version"]) != state.get("aggregate_version")
            or not self._aggregate_is_current(aggregate_row["state"])
        ):
            raise ServiceError("aggregate_not_current", "aggregate evidence requires recalculation", 409)
        decision = command.get("decision")
        note = command.get("note")
        if not isinstance(note, str) or not note.strip() or len(note) > 1000:
            raise ServiceError("invalid_lesson_review", "review note is required and bounded", 400)
        try:
            reviewed = review_lesson_revision(
                state, authority["actor_id"], str(decision), note.strip()
            )
        except ContractError as exc:
            message = str(exc)
            if "lesson_self_approval" in message:
                raise ServiceError("self_review_forbidden", "an author cannot approve their own revision", 409) from exc
            raise ServiceError("invalid_lesson_review", "lesson review request is invalid", 400) from exc
        reviewed["review"].update({
            "reviewed_at": utc_now(),
                "authority_scope": authority["scope"],
                "authority_status": "declared_not_verified",
        })
        reviewed["accepted_for_later_learners"] = decision == "accept"
        result = self._mutate(
            "learning.lesson_revision_reviewed",
            idempotency_key,
            proposal_id,
            LESSON_REVISION_OBJECT_TYPE,
            reviewed,
            actor_id=authority["actor_id"],
            idempotency_payload=command,
            expected_object_version=expected,
        )
        result["revision"] = self._safe_lesson_revision(result.pop("state"))
        return result

    def learning_lesson_select(self, command: Mapping[str, Any]) -> Dict[str, Any]:
        allowed = {"card_id", "lesson_version", "learner_id", "authority"}
        if not isinstance(command, Mapping) or set(command) - allowed:
            raise ServiceError("invalid_lesson_selection", "lesson selection request is invalid", 400)
        learner_id = self._text(command.get("learner_id"), "learner_id")
        authority = self._learning_authority(
            command,
            scope="lesson_revision.select",
            roles={"learner", "teacher"},
        )
        if authority["role"] == "learner" and authority["actor_id"] != learner_id:
            raise ServiceError("operation_authority_denied", "operation authority does not permit this learner", 403)
        _aggregate_id, code, _card_id, lesson_version = self._aggregate_identity(
            command.get("card_id"), command.get("lesson_version")
        )
        selected = self._eligible_lesson_selection(code, lesson_version, learner_id)
        selection = copy.deepcopy(selected)
        selection.pop("candidate_code", None)
        selection["operation_authority_status"] = "declared_not_verified"
        return {
            "ok": True,
            "candidate_code": code,
            "selection": selection,
        }

    def learning_intelligence(self) -> Dict[str, Any]:
        aggregates: Dict[str, Dict[str, Any]] = {}
        for event in self.storage.events("public"):
            projection = event.get("payload", {}).get("projection", {})
            if projection.get("object_type") == LEARNING_AGGREGATE_OBJECT_TYPE:
                state = copy.deepcopy(dict(projection.get("state", {})))
                aggregates[str(projection.get("object_id"))] = state
        safe_aggregates = []
        for aggregate_id in sorted(aggregates):
            state = aggregates[aggregate_id]
            state["effective_status"] = (
                "invalidated"
                if state.get("status") == "invalidated"
                else state.get("status")
                if self._aggregate_is_current(state)
                else "recalculation_required"
            )
            safe_aggregates.append(state)
        revisions = [
            self._safe_lesson_revision(state)
            for state in self._latest_states(LESSON_REVISION_OBJECT_TYPE)
        ]
        active_consents = sum(
            state.get("status") == "active"
            for state in self._latest_states(LEARNING_CONSENT_OBJECT_TYPE)
        )
        return {
            "ok": True,
            "schema_version": "hapa.language.learning-intelligence-status.v1",
            "aggregates": safe_aggregates,
            "revisions": revisions,
            "consent_summary": {
                "active_records": active_consents,
                "purpose": "aggregate_research",
                "scope": "lesson-effectiveness",
                "identities_exposed": False,
            },
            "capabilities": {
                "api": "available_protected",
                "cli": "available_json",
                "browser_ui": "unavailable_not_implemented",
            },
        }

    def learning_intelligence_dry_run(
        self,
        action: str,
        command: Mapping[str, Any],
        idempotency_key: Optional[str] = None,
    ) -> Dict[str, Any]:
        methods = {
            "consent": "learning_consent",
            "derive": "learning_aggregate_derive",
            "withdraw": "learning_aggregate_withdraw",
            "propose": "lesson_revision_propose",
            "review": "lesson_revision_review",
        }
        if action not in methods:
            raise ServiceError("invalid_request", "learning-intelligence dry-run action is unsupported", 400)
        key = (
            self._validated_idempotency_key(idempotency_key)
            if idempotency_key is not None
            else "learning.dry-run." + uuid.uuid4().hex
        )
        before = {
            partition: len(self.storage.events(partition))
            for partition in ("private", "public")
        }
        with tempfile.TemporaryDirectory(prefix="hapa-language-learning-plan-") as temporary:
            clone_storage = Storage(temporary)
            for partition in ("private", "public"):
                source = self.storage.connect(partition)
                target = clone_storage.connect(partition)
                try:
                    source.backup(target)
                    target.commit()
                finally:
                    target.close()
                    source.close()
            clone = HapaLanguageService(
                data_root=self.data_root,
                storage=clone_storage,
                sync_runtime=None,
                identity_signer=_PlanningSigner(),
            )
            clone_before = {
                partition: len(clone.storage.events(partition))
                for partition in ("private", "public")
            }
            result = getattr(clone, methods[action])(command, key)
            clone_after = {
                partition: len(clone.storage.events(partition))
                for partition in ("private", "public")
            }
        after = {
            partition: len(self.storage.events(partition))
            for partition in ("private", "public")
        }
        if before != after:
            raise ServiceError(
                "dry_run_isolation_failed",
                "dry-run could not prove that live history was unchanged",
                500,
            )
        target = result.get("aggregate") or result.get("revision") or result.get("consent") or {}
        plan = {
            "target_type": methods[action],
            "would_append_events": {
                partition: clone_after[partition] - clone_before[partition]
                for partition in clone_before
            },
            "status": target.get("status"),
            "next_version": target.get("version"),
            "cohort_size": target.get("evidence", {}).get("cohort_size")
            if isinstance(target.get("evidence"), Mapping) else None,
            "claim_class": target.get("truth_labels", {}).get("claim_class")
            if isinstance(target.get("truth_labels"), Mapping) else None,
            "private_identifiers_exposed": False,
        }
        return {
            "ok": True,
            "dry_run": True,
            "status": "validated_not_applied",
            "operation": "learning-intelligence.%s" % action,
            "truth_state": "live_history_unchanged",
            "plan": {key: value for key, value in plan.items() if value is not None},
        }

    @staticmethod
    def _trajectory_request(
        command: Mapping[str, Any], allowed: set, *, operation: str
    ) -> Dict[str, Any]:
        if not isinstance(command, Mapping) or set(command) - allowed:
            raise ServiceError(
                "invalid_transfer_hypothesis",
                "%s request is invalid" % operation,
                400,
            )
        return copy.deepcopy(dict(command))

    def _trajectory_profile(self, learner_id: str) -> Dict[str, Any]:
        row = self.storage.projection("private", self._profile_id(learner_id))
        if row is None or row.get("state", {}).get("onboarding_complete") is not True:
            raise ServiceError(
                "profile_required",
                "complete onboarding before using transfer trajectories",
                409,
            )
        state = copy.deepcopy(dict(row["state"]))
        try:
            languages = self._profile_values(
                state.get("known_languages"),
                "known_languages",
                maximum=12,
                maximum_length=64,
                normalize_nfc=True,
            )
        except ServiceError as exc:
            raise ServiceError(
                "profile_contract_mismatch",
                "saved profile languages do not match the trajectory contract",
                409,
            ) from exc
        return {
            "state": state,
            "known_languages": languages,
            "object_version": int(row["object_version"]),
            "state_digest": str(row["state_digest"]),
        }

    @staticmethod
    def _trajectory_target(card: Mapping[str, Any], supplied: Any) -> str:
        raw_languages = card.get("languages")
        if not isinstance(raw_languages, list):
            raise ServiceError(
                "trajectory_history_invalid",
                "Card target-language history is invalid",
                500,
            )
        languages = [value for value in raw_languages if isinstance(value, str)]
        concrete = [value for value in languages if value.casefold() != "und"]
        if supplied is None:
            if len(concrete) != 1:
                raise ServiceError(
                    "target_language_required",
                    "an explicit Card target language is required",
                    400,
                )
            return concrete[0]
        if not isinstance(supplied, str) or not supplied.strip():
            raise ServiceError(
                "target_language_not_in_card",
                "target language must be a language declared by the Card",
                400,
            )
        selected = unicodedata.normalize("NFC", supplied.strip())
        if selected.casefold() == "und":
            raise ServiceError(
                "undefined_target_language",
                "undefined language cannot be selected as a trajectory target",
                400,
            )
        by_key = {value.casefold(): value for value in concrete}
        if selected.casefold() not in by_key:
            raise ServiceError(
                "target_language_not_in_card",
                "target language must be a language declared by the Card",
                400,
            )
        return by_key[selected.casefold()]

    def _trajectory_scope(self, command: Mapping[str, Any]) -> Dict[str, Any]:
        learner = self._text(command.get("learner_id", "learner:local"), "learner_id")
        code = self._code(command.get("card_id"))
        card = self._cards[code]
        profile = self._trajectory_profile(learner)
        target = self._trajectory_target(card, command.get("target_language"))
        supplied_languages = command.get("known_languages")
        if supplied_languages is not None:
            try:
                explicit = self._profile_values(
                    supplied_languages,
                    "known_languages",
                    maximum=12,
                    maximum_length=64,
                    normalize_nfc=True,
                )
            except ServiceError as exc:
                raise ServiceError(
                    "known_language_profile_mismatch",
                    "requested known languages do not match the learner profile",
                    409,
                ) from exc
            if {value.casefold() for value in explicit} != {
                value.casefold() for value in profile["known_languages"]
            }:
                raise ServiceError(
                    "known_language_profile_mismatch",
                    "requested known languages do not match the learner profile",
                    409,
                )
        return {
            "learner_id": learner,
            "candidate_code": code,
            "card": card,
            "card_id": str(card["identity"]["global_id"]),
            "target_language": target,
            "profile": profile,
        }

    def _trajectory_practice_events(
        self, learner_id: str, card_id: str
    ) -> Tuple[List[Dict[str, Any]], set]:
        events: List[Dict[str, Any]] = []
        excluded_ids: set = set()
        for state in self._latest_states("practice"):
            if state.get("learner_id") != learner_id or state.get("card_id") != card_id:
                continue
            event_id = state.get("event_id") or state.get("practice_id")
            if state.get("schema_version") != LEARNER_EVENT_SCHEMA:
                if isinstance(event_id, str):
                    excluded_ids.add(event_id)
                continue
            retention = state.get("retention")
            withdrawal = retention.get("withdrawal_state") if isinstance(retention, Mapping) else None
            if withdrawal in {"withdrawn", "deleted"}:
                if isinstance(event_id, str):
                    excluded_ids.add(event_id)
                continue
            event = {field: copy.deepcopy(state.get(field)) for field in LEARNER_EVENT_FIELDS}
            events.append(event)
        return events, excluded_ids

    def _trajectory_chain_states(self) -> List[Dict[str, Any]]:
        normalized: List[Dict[str, Any]] = []
        try:
            for state in self._latest_states(TRANSFER_CHAIN_OBJECT_TYPE):
                history = state.get("history")
                version = state.get("version")
                if (
                    state.get("schema_version") != TRANSFER_CHAIN_SCHEMA
                    or not isinstance(history, list)
                    or not history
                    or isinstance(version, bool)
                    or not isinstance(version, int)
                    or version != len(history)
                ):
                    raise ValueError("invalid chain projection")
                validated = [validate_transfer_hypothesis(item) for item in history]
                root = validated[0]
                head = validated[-1]
                if (
                    root["revision_of"] is not None
                    or state.get("root_hypothesis_id") != root["hypothesis_id"]
                    or state.get("head_hypothesis_id") != head["hypothesis_id"]
                ):
                    raise ValueError("invalid chain identity")
                row = copy.deepcopy(dict(state))
                row["history"] = validated
                normalized.append(row)
        except (ContractError, TypeError, ValueError) as exc:
            raise ServiceError(
                "trajectory_history_invalid",
                "stored transfer-trajectory history is invalid",
                500,
            ) from exc
        normalized.sort(key=lambda row: str(row["root_hypothesis_id"]))
        return normalized

    @staticmethod
    def _matching_trajectory_chains(
        chains: List[Dict[str, Any]], learner_id: str, card_id: str, target_language: str
    ) -> List[Dict[str, Any]]:
        return [
            chain
            for chain in chains
            if chain["history"][0]["learner_id"] == learner_id
            and chain["history"][0]["card_id"] == card_id
            and chain["history"][0]["target_language"].casefold()
            == target_language.casefold()
        ]

    @staticmethod
    def _chain_hypotheses(chains: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        return [
            copy.deepcopy(hypothesis)
            for chain in chains
            for hypothesis in chain["history"]
        ]

    @staticmethod
    def _ensure_evidence_available(
        hypothesis: Mapping[str, Any], events: List[Mapping[str, Any]], excluded_ids: set
    ) -> None:
        available = {str(event.get("event_id")) for event in events}
        referenced = set(hypothesis.get("evidence_ids", [])) | set(
            hypothesis.get("counterevidence_ids", [])
        )
        if referenced & excluded_ids:
            raise ServiceError(
                "trajectory_evidence_unavailable",
                "referenced practice evidence is no longer available",
                409,
            )
        if referenced - available:
            raise ServiceError(
                "trajectory_evidence_unavailable",
                "referenced practice evidence is outside this learner and Card trajectory",
                409,
            )

    @staticmethod
    def _raise_trajectory_contract(
        exc: ContractError, *, stored: bool = False
    ) -> None:
        if stored:
            raise ServiceError(
                "trajectory_history_invalid",
                "stored transfer-trajectory history is invalid",
                500,
            ) from exc
        if exc.code == "duplicate_hypothesis_root":
            raise ServiceError(
                "duplicate_hypothesis",
                "an equivalent hypothesis root already exists",
                409,
            ) from exc
        if exc.code == "terminal_hypothesis":
            raise ServiceError(
                "hypothesis_terminal",
                "a rejected or withdrawn hypothesis cannot be revised",
                409,
            ) from exc
        raise ServiceError(
            "invalid_transfer_hypothesis",
            "transfer hypothesis does not match the bounded trajectory contract",
            400,
        ) from exc

    @staticmethod
    def _trajectory_timestamp(previous: Optional[str] = None) -> str:
        selected = datetime.now(timezone.utc)
        if previous is not None:
            pattern = (
                "%Y-%m-%dT%H:%M:%S.%fZ"
                if "." in previous
                else "%Y-%m-%dT%H:%M:%SZ"
            )
            prior = datetime.strptime(previous, pattern).replace(tzinfo=timezone.utc)
            if selected <= prior:
                selected = prior + timedelta(microseconds=1)
        rendered = selected.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S")
        if selected.microsecond:
            rendered += "." + ("%06d" % selected.microsecond).rstrip("0")
        return rendered + "Z"

    @staticmethod
    def _trajectory_mutation_result(result: Mapping[str, Any]) -> Dict[str, Any]:
        state = result.get("state")
        if not isinstance(state, Mapping):
            raise ServiceError(
                "trajectory_history_invalid",
                "stored transfer-trajectory history is invalid",
                500,
            )
        history = state.get("history")
        if not isinstance(history, list) or not history:
            raise ServiceError(
                "trajectory_history_invalid",
                "stored transfer-trajectory history is invalid",
                500,
            )
        return {
            "ok": True,
            "receipt": copy.deepcopy(dict(result.get("receipt", {}))),
            "hypothesis": copy.deepcopy(history[-1]),
            "chain_receipt": {
                "root_hypothesis_id": state.get("root_hypothesis_id"),
                "recorded_head_hypothesis_id": state.get("head_hypothesis_id"),
                "recorded_version": state.get("version"),
            },
        }

    def _validate_stored_trajectory(
        self,
        events: List[Dict[str, Any]],
        hypotheses: List[Dict[str, Any]],
        known_languages: List[str],
        target_language: str,
        excluded_ids: set,
    ) -> None:
        for hypothesis in hypotheses:
            self._ensure_evidence_available(hypothesis, events, excluded_ids)
        try:
            project_learning_trajectory(
                events,
                hypotheses,
                known_languages=known_languages,
                target_language=target_language,
            )
        except ContractError as exc:
            self._raise_trajectory_contract(exc, stored=True)

    def trajectory_hypothesis_propose(
        self, command: Mapping[str, Any], idempotency_key: str
    ) -> Dict[str, Any]:
        allowed = {
            "card_id",
            "learner_id",
            "lesson_id",
            "target_language",
            "known_languages",
            "concept_domain",
            "statement_code",
            "known_language_patterns",
            "learner_position",
            "confidence",
            "evidence_ids",
            "counterevidence_ids",
        }
        normalized = self._trajectory_request(command, allowed, operation="proposal")
        if "lesson_id" not in normalized:
            raise ServiceError(
                "invalid_transfer_hypothesis",
                "proposal must explicitly declare lesson scope",
                400,
            )
        normalized.setdefault("learner_id", "learner:local")
        normalized.setdefault("learner_position", "unreviewed")
        normalized.setdefault("counterevidence_ids", [])
        replay = self._replay("transfer_hypothesis.proposed", idempotency_key, normalized)
        if replay is not None:
            return self._trajectory_mutation_result(replay)
        key = self._validated_idempotency_key(idempotency_key)
        with self._mutation_lock:
            scope = self._trajectory_scope(normalized)
            events, excluded_ids = self._trajectory_practice_events(
                scope["learner_id"], scope["card_id"]
            )
            if not events:
                raise ServiceError(
                    "trajectory_not_found",
                    "no accountable practice trajectory was found",
                    404,
                )
            chains = self._matching_trajectory_chains(
                self._trajectory_chain_states(),
                scope["learner_id"],
                scope["card_id"],
                scope["target_language"],
            )
            existing = self._chain_hypotheses(chains)
            if existing:
                self._validate_stored_trajectory(
                    events,
                    existing,
                    scope["profile"]["known_languages"],
                    scope["target_language"],
                    excluded_ids,
                )
            hypothesis_id = "hypothesis:" + str(
                uuid.uuid5(
                    uuid.NAMESPACE_URL,
                    "hapa-language:transfer_hypothesis.proposed:%s" % key,
                )
            )
            candidate_value = {
                "schema_version": TRANSFER_HYPOTHESIS_SCHEMA,
                "hypothesis_id": hypothesis_id,
                "learner_id": scope["learner_id"],
                "card_id": scope["card_id"],
                "lesson_id": normalized.get("lesson_id"),
                "target_language": scope["target_language"],
                "concept_domain": normalized.get("concept_domain"),
                "statement_code": normalized.get("statement_code"),
                "known_language_patterns": normalized.get("known_language_patterns"),
                "status": "candidate",
                "learner_position": normalized.get("learner_position"),
                "confidence": normalized.get("confidence"),
                "evidence_ids": normalized.get("evidence_ids"),
                "counterevidence_ids": normalized.get("counterevidence_ids"),
                "revision_of": None,
                "recorded_at": self._trajectory_timestamp(),
                "truth_status": TRANSFER_TRUTH_STATUS,
                "privacy_class": "private_learner",
                "export_class": "never",
                "extensions": {},
            }
            try:
                candidate = validate_transfer_hypothesis(candidate_value)
            except ContractError as exc:
                self._raise_trajectory_contract(exc)
            self._ensure_evidence_available(candidate, events, excluded_ids)
            try:
                projection = project_learning_trajectory(
                    events,
                    existing + [candidate],
                    known_languages=scope["profile"]["known_languages"],
                    target_language=scope["target_language"],
                )
            except ContractError as exc:
                self._raise_trajectory_contract(exc)
            state = {
                "schema_version": TRANSFER_CHAIN_SCHEMA,
                "record_type": "transfer_hypothesis_chain",
                "candidate_code": scope["candidate_code"],
                "root_hypothesis_id": candidate["hypothesis_id"],
                "head_hypothesis_id": candidate["hypothesis_id"],
                "history": [candidate],
                "known_languages_snapshot": projection["known_languages"],
                "profile_object_version": scope["profile"]["object_version"],
                "profile_state_digest": scope["profile"]["state_digest"],
                "card_version": scope["card"]["identity"]["version"],
                "privacy_class": "private_learner",
                "export_class": "never",
            }
            result = self._mutate(
                "transfer_hypothesis.proposed",
                key,
                candidate["hypothesis_id"],
                TRANSFER_CHAIN_OBJECT_TYPE,
                state,
                actor_id=scope["learner_id"],
                idempotency_payload=normalized,
                expected_object_version=0,
            )
            return self._trajectory_mutation_result(result)

    def trajectory_hypothesis_revise(
        self, command: Mapping[str, Any], idempotency_key: str
    ) -> Dict[str, Any]:
        allowed = {
            "revision_of",
            "expected_version",
            "status",
            "learner_position",
            "confidence",
            "statement_code",
            "known_language_patterns",
            "evidence_ids",
            "counterevidence_ids",
            "known_languages",
        }
        normalized = self._trajectory_request(command, allowed, operation="revision")
        replay = self._replay("transfer_hypothesis.revised", idempotency_key, normalized)
        if replay is not None:
            return self._trajectory_mutation_result(replay)
        key = self._validated_idempotency_key(idempotency_key)
        parent_id = normalized.get("revision_of")
        if not isinstance(parent_id, str) or not parent_id:
            raise ServiceError(
                "invalid_transfer_hypothesis",
                "revision must name its immediate prior hypothesis",
                400,
            )
        expected = normalized.get("expected_version")
        if isinstance(expected, bool) or not isinstance(expected, int) or expected < 1:
            raise ServiceError(
                "invalid_transfer_hypothesis",
                "revision must include a positive expected version",
                400,
            )
        with self._mutation_lock:
            chains = self._trajectory_chain_states()
            chain = next(
                (
                    item
                    for item in chains
                    if any(row["hypothesis_id"] == parent_id for row in item["history"])
                ),
                None,
            )
            if chain is None:
                raise ServiceError("hypothesis_not_found", "hypothesis was not found", 404)
            if chain["head_hypothesis_id"] != parent_id:
                raise ServiceError(
                    "hypothesis_not_current",
                    "revision must name the current hypothesis head",
                    409,
                )
            if chain["version"] != expected:
                raise ServiceError("stale_version", "stored version has changed", 409)
            parent = chain["history"][-1]
            scope_command: Dict[str, Any] = {
                "learner_id": parent["learner_id"],
                "card_id": parent["card_id"],
                "target_language": parent["target_language"],
            }
            if "known_languages" in normalized:
                scope_command["known_languages"] = normalized["known_languages"]
            scope = self._trajectory_scope(scope_command)
            events, excluded_ids = self._trajectory_practice_events(
                scope["learner_id"], scope["card_id"]
            )
            if not events:
                raise ServiceError(
                    "trajectory_not_found",
                    "no accountable practice trajectory was found",
                    404,
                )
            matching = self._matching_trajectory_chains(
                chains,
                scope["learner_id"],
                scope["card_id"],
                scope["target_language"],
            )
            existing = self._chain_hypotheses(matching)
            self._validate_stored_trajectory(
                events,
                existing,
                scope["profile"]["known_languages"],
                scope["target_language"],
                excluded_ids,
            )
            revision_value = copy.deepcopy(parent)
            for field in (
                "statement_code",
                "known_language_patterns",
                "evidence_ids",
                "counterevidence_ids",
            ):
                if field in normalized:
                    revision_value[field] = copy.deepcopy(normalized[field])
            revision_value.update(
                {
                    "hypothesis_id": "hypothesis:"
                    + str(
                        uuid.uuid5(
                            uuid.NAMESPACE_URL,
                            "hapa-language:transfer_hypothesis.revised:%s" % key,
                        )
                    ),
                    "status": normalized.get("status"),
                    "learner_position": normalized.get("learner_position"),
                    "confidence": normalized.get("confidence"),
                    "revision_of": parent["hypothesis_id"],
                    "recorded_at": self._trajectory_timestamp(parent["recorded_at"]),
                    "privacy_class": "private_learner",
                    "export_class": "never",
                    "extensions": {},
                }
            )
            try:
                revision = revise_transfer_hypothesis(parent, revision_value)
            except ContractError as exc:
                self._raise_trajectory_contract(exc)
            self._ensure_evidence_available(revision, events, excluded_ids)
            try:
                projection = project_learning_trajectory(
                    events,
                    existing + [revision],
                    known_languages=scope["profile"]["known_languages"],
                    target_language=scope["target_language"],
                )
            except ContractError as exc:
                self._raise_trajectory_contract(exc)
            state = {
                "schema_version": TRANSFER_CHAIN_SCHEMA,
                "record_type": "transfer_hypothesis_chain",
                "candidate_code": chain["candidate_code"],
                "root_hypothesis_id": chain["root_hypothesis_id"],
                "head_hypothesis_id": revision["hypothesis_id"],
                "history": chain["history"] + [revision],
                "known_languages_snapshot": projection["known_languages"],
                "profile_object_version": scope["profile"]["object_version"],
                "profile_state_digest": scope["profile"]["state_digest"],
                "card_version": scope["card"]["identity"]["version"],
                "privacy_class": "private_learner",
                "export_class": "never",
            }
            result = self._mutate(
                "transfer_hypothesis.revised",
                key,
                str(chain["root_hypothesis_id"]),
                TRANSFER_CHAIN_OBJECT_TYPE,
                state,
                actor_id=scope["learner_id"],
                idempotency_payload=normalized,
                expected_object_version=expected,
            )
            return self._trajectory_mutation_result(result)

    def trajectory_project(self, command: Mapping[str, Any]) -> Dict[str, Any]:
        normalized = self._trajectory_request(
            command,
            {"card_id", "learner_id", "target_language", "known_languages"},
            operation="projection",
        )
        with self._mutation_lock:
            scope = self._trajectory_scope(normalized)
            events, excluded_ids = self._trajectory_practice_events(
                scope["learner_id"], scope["card_id"]
            )
            if not events:
                raise ServiceError(
                    "trajectory_not_found",
                    "no accountable practice trajectory was found",
                    404,
                )
            chains = self._matching_trajectory_chains(
                self._trajectory_chain_states(),
                scope["learner_id"],
                scope["card_id"],
                scope["target_language"],
            )
            hypotheses = self._chain_hypotheses(chains)
            for hypothesis in hypotheses:
                self._ensure_evidence_available(hypothesis, events, excluded_ids)
            try:
                projection = project_learning_trajectory(
                    events,
                    hypotheses,
                    known_languages=scope["profile"]["known_languages"],
                    target_language=scope["target_language"],
                )
            except ContractError as exc:
                self._raise_trajectory_contract(exc, stored=True)
            by_root = {str(chain["root_hypothesis_id"]): chain for chain in chains}
            heads = []
            for root_id in projection["hypothesis_lineage"]["independent_root_ids"]:
                chain = by_root[root_id]
                heads.append(
                    {
                        "root_hypothesis_id": root_id,
                        "head_hypothesis_id": chain["head_hypothesis_id"],
                        "expected_version": chain["version"],
                    }
                )
            return {"ok": True, "trajectory": projection, "hypothesis_heads": heads}

    def trajectory_dry_run(
        self,
        action: str,
        command: Mapping[str, Any],
        idempotency_key: Optional[str] = None,
    ) -> Dict[str, Any]:
        if action not in {"propose", "revise"}:
            raise ServiceError(
                "invalid_transfer_hypothesis",
                "trajectory dry-run action is unsupported",
                400,
            )
        key = (
            self._validated_idempotency_key(idempotency_key)
            if idempotency_key is not None
            else "trajectory.dry-run." + uuid.uuid4().hex
        )
        original_before = {
            partition: len(self.storage.events(partition))
            for partition in ("private", "public")
        }
        with tempfile.TemporaryDirectory(prefix="hapa-language-trajectory-plan-") as temporary:
            clone_storage = Storage(temporary)
            for partition in ("private", "public"):
                source = self.storage.connect(partition)
                target = clone_storage.connect(partition)
                try:
                    source.backup(target)
                    target.commit()
                finally:
                    target.close()
                    source.close()
            clone = HapaLanguageService(
                data_root=self.data_root,
                storage=clone_storage,
                sync_runtime=None,
            )
            clone_before = {
                partition: len(clone.storage.events(partition))
                for partition in ("private", "public")
            }
            method = (
                clone.trajectory_hypothesis_propose
                if action == "propose"
                else clone.trajectory_hypothesis_revise
            )
            result = method(command, key)
            clone_after = {
                partition: len(clone.storage.events(partition))
                for partition in ("private", "public")
            }
        original_after = {
            partition: len(self.storage.events(partition))
            for partition in ("private", "public")
        }
        if original_after != original_before:
            raise ServiceError(
                "dry_run_isolation_failed",
                "dry-run could not prove that live history was unchanged",
                500,
            )
        hypothesis = result["hypothesis"]
        receipt = result.get("receipt", {})
        chain_receipt = result["chain_receipt"]
        return {
            "ok": True,
            "dry_run": True,
            "status": "validated_not_applied",
            "operation": "trajectory.%s" % action,
            "truth_state": "live_history_unchanged",
            "plan": {
                "target_type": TRANSFER_CHAIN_OBJECT_TYPE,
                "would_append_events": {
                    partition: clone_after[partition] - clone_before[partition]
                    for partition in clone_before
                },
                "idempotent_replay": receipt.get("idempotent") is True,
                "next_version": chain_receipt["recorded_version"],
                "candidate_code": self._code(hypothesis["card_id"]),
                "target_language": hypothesis["target_language"],
                "status": hypothesis["status"],
                "privacy_class": hypothesis["privacy_class"],
                "export_class": hypothesis["export_class"],
            },
        }

    @staticmethod
    def _raise_governance_contract(
        exc: ContractError, *, stored: bool = False
    ) -> None:
        if stored:
            raise ServiceError(
                "governance_history_invalid",
                "stored evidence-review history is invalid",
                500,
            ) from exc
        status = 409 if exc.code in GOVERNANCE_CONFLICT_CODES else 400
        raise ServiceError(exc.code, exc.message, status) from exc

    @staticmethod
    def _governance_compact_summary(
        projection: Mapping[str, Any], last_action_id: str
    ) -> Dict[str, Any]:
        return {
            "status": projection["status"],
            "terminal": projection["terminal"],
            "teaching_accepted": projection["teaching_accepted"],
            "serving_excluded": projection["serving_excluded"],
            "unresolved_decision_count": len(projection["unresolved_decisions"]),
            "last_action_id": last_action_id,
        }

    @staticmethod
    def _governance_header_state(review_case: Mapping[str, Any]) -> Dict[str, Any]:
        return {
            "schema_version": GOVERNANCE_EVENT_STATE_SCHEMA,
            "record_kind": "review_case_header",
            "review_case": copy.deepcopy(dict(review_case)),
        }

    @classmethod
    def _governance_action_state(
        cls,
        action: Mapping[str, Any],
        projection: Mapping[str, Any],
    ) -> Dict[str, Any]:
        action_id = str(action["action_id"])
        return {
            "schema_version": GOVERNANCE_EVENT_STATE_SCHEMA,
            "record_kind": "review_action_append",
            "review_case_id": action["review_case_id"],
            "last_action": copy.deepcopy(dict(action)),
            "summary": cls._governance_compact_summary(projection, action_id),
        }

    def _governance_event_groups(self) -> Dict[str, List[Mapping[str, Any]]]:
        groups: Dict[str, List[Mapping[str, Any]]] = {}
        for event in self.storage.events("private"):
            projection = event.get("payload", {}).get("projection", {})
            if projection.get("object_type") != "review_case":
                continue
            review_case_id = projection.get("object_id")
            if not isinstance(review_case_id, str) or not review_case_id:
                raise ServiceError(
                    "governance_history_invalid",
                    "stored evidence-review event has no case identity",
                    500,
                )
            groups.setdefault(review_case_id, []).append(event)
        for review_case_id, events in groups.items():
            versions = []
            seen_versions = set()
            for event in events:
                version = event.get("aggregate_version")
                if (
                    isinstance(version, bool)
                    or not isinstance(version, int)
                    or version < 1
                    or version in seen_versions
                ):
                    raise ServiceError(
                        "governance_history_invalid",
                        "stored evidence-review event versions are invalid",
                        500,
                    )
                versions.append(version)
                seen_versions.add(version)
            events.sort(key=lambda event: int(event["aggregate_version"]))
            if sorted(versions) != list(range(1, len(events) + 1)):
                raise ServiceError(
                    "governance_history_invalid",
                    "stored evidence-review event versions are not contiguous",
                    500,
                )
        return groups

    def _governance_rebuild_events(
        self,
        review_case_id: str,
        events: List[Mapping[str, Any]],
        *,
        through_version: Optional[int] = None,
    ) -> Tuple[Dict[str, Any], int]:
        if not events:
            raise ServiceError("review_case_not_found", "review case was not found", 404)
        maximum = len(events) if through_version is None else through_version
        if isinstance(maximum, bool) or not isinstance(maximum, int) or maximum < 1:
            raise ServiceError(
                "governance_history_invalid",
                "evidence-review replay version is invalid",
                500,
            )
        if maximum > len(events):
            raise ServiceError(
                "governance_history_invalid",
                "evidence-review replay version is absent",
                500,
            )
        selected = events[:maximum]
        review_case: Optional[Dict[str, Any]] = None
        final_summary: Optional[Mapping[str, Any]] = None
        for expected_version, event in enumerate(selected, start=1):
            projection = event.get("payload", {}).get("projection", {})
            state = projection.get("state")
            if (
                event.get("aggregate_id") != review_case_id
                or event.get("aggregate_version") != expected_version
                or projection.get("object_id") != review_case_id
                or projection.get("version") != expected_version
                or not isinstance(state, Mapping)
                or state.get("version") != expected_version
                or state.get("schema_version") != GOVERNANCE_EVENT_STATE_SCHEMA
            ):
                raise ServiceError(
                    "governance_history_invalid",
                    "stored evidence-review event sequence is invalid",
                    500,
                )
            if expected_version == 1:
                if (
                    event.get("event_type") != "governance.review_case_opened"
                    or set(state)
                    != {"schema_version", "record_kind", "review_case", "version"}
                    or state.get("record_kind") != "review_case_header"
                    or not isinstance(state.get("review_case"), Mapping)
                ):
                    raise ServiceError(
                        "governance_history_invalid",
                        "stored evidence-review header is invalid",
                        500,
                    )
                review_case = copy.deepcopy(dict(state["review_case"]))
                if review_case.get("review_case_id") != review_case_id or review_case.get("actions") != []:
                    raise ServiceError(
                        "governance_history_invalid",
                        "stored evidence-review header is not an empty exact case",
                        500,
                    )
                continue
            if (
                event.get("event_type") != "governance.review_action_appended"
                or set(state)
                != {
                    "schema_version",
                    "record_kind",
                    "review_case_id",
                    "last_action",
                    "summary",
                    "version",
                }
                or state.get("record_kind") != "review_action_append"
                or state.get("review_case_id") != review_case_id
                or not isinstance(state.get("last_action"), Mapping)
                or not isinstance(state.get("summary"), Mapping)
            ):
                raise ServiceError(
                    "governance_history_invalid",
                    "stored evidence-review action event is invalid",
                    500,
                )
            assert review_case is not None
            action = copy.deepcopy(dict(state["last_action"]))
            if state["summary"].get("last_action_id") != action.get("action_id"):
                raise ServiceError(
                    "governance_history_invalid",
                    "stored evidence-review action summary is invalid",
                    500,
                )
            self._validate_governance_action_lane(action, stored=True)
            review_case["actions"].append(action)
            final_summary = state["summary"]
        assert review_case is not None
        try:
            normalized = validate_review_case(review_case)
            projection = project_review_case(normalized)
        except ContractError as exc:
            self._raise_governance_contract(exc, stored=True)
            raise AssertionError("unreachable")
        if final_summary is not None:
            expected_summary = self._governance_compact_summary(
                projection, normalized["actions"][-1]["action_id"]
            )
            if dict(final_summary) != expected_summary:
                raise ServiceError(
                    "governance_history_invalid",
                    "stored evidence-review projection summary is invalid",
                    500,
                )
        return normalized, maximum

    def _governance_case_at_version(
        self, review_case_id: str, version: Optional[int] = None
    ) -> Tuple[Dict[str, Any], int]:
        events = self._governance_event_groups().get(review_case_id)
        if events is None:
            raise ServiceError("review_case_not_found", "review case was not found", 404)
        return self._governance_rebuild_events(
            review_case_id, events, through_version=version
        )

    def _governance_case_payload(
        self,
        review_case: Mapping[str, Any],
        version: int,
        *,
        receipt: Optional[Mapping[str, Any]] = None,
        action_key: Optional[str] = None,
    ) -> Dict[str, Any]:
        try:
            review_case = validate_review_case(review_case)
        except ContractError as exc:
            self._raise_governance_contract(exc, stored=True)
            raise AssertionError("unreachable")
        try:
            projection = project_review_case(review_case)
        except ContractError as exc:
            self._raise_governance_contract(exc, stored=True)
            raise AssertionError("unreachable")
        payload: Dict[str, Any] = {
            "ok": True,
            "review_case": review_case,
            "projection": projection,
            "resume": {
                "expected_version": version,
                "previous_action_id": (
                    review_case["actions"][-1]["action_id"]
                    if review_case["actions"]
                    else None
                ),
                "terminal": projection["terminal"],
            },
        }
        if receipt is not None:
            payload["receipt"] = copy.deepcopy(dict(receipt))
        if action_key is not None:
            action = next(
                (
                    row
                    for row in review_case["actions"]
                    if row["idempotency_key"] == action_key
                ),
                None,
            )
            if action is None:
                raise ServiceError(
                    "governance_history_invalid",
                    "stored evidence-review history is missing its appended action",
                    500,
                )
            payload["action"] = copy.deepcopy(action)
        return payload

    def _governance_claim(
        self, target_id: str, target_version: str
    ) -> Tuple[str, Dict[str, Any]]:
        for code, claim_set in self._claims.items():
            for claim in claim_set["claims"]:
                identity = claim["identity"]
                if identity["global_id"] != target_id:
                    continue
                if identity["version"] != target_version:
                    raise ServiceError(
                        "target_version_mismatch",
                        "claim target version does not match committed content",
                        409,
                    )
                return code, copy.deepcopy(claim)
        raise ServiceError("claim_not_found", "claim target was not found", 404)

    @staticmethod
    def _governance_contribution_scope(value: Any) -> Dict[str, Any]:
        if value is None:
            raw: Mapping[str, Any] = {}
        elif isinstance(value, Mapping):
            raw = value
        else:
            raise ServiceError(
                "invalid_contribution_scope",
                "stored contribution scope is invalid",
                409,
            )
        allowed = set(GOVERNANCE_SCOPE_LIST_FIELDS) | {"time"}
        if set(raw) - allowed:
            raise ServiceError(
                "invalid_contribution_scope",
                "stored contribution scope has unsupported fields",
                409,
            )
        scope: Dict[str, Any] = {
            field: copy.deepcopy(raw.get(field, []))
            for field in GOVERNANCE_SCOPE_LIST_FIELDS
        }
        scope["time"] = copy.deepcopy(raw.get("time", {}))
        return scope

    def _governance_evidence_registry(self) -> Dict[str, Dict[str, Any]]:
        registry: Dict[str, Dict[str, Any]] = {}
        for source_id, source in self._sources.items():
            identity = source.get("identity", {})
            native_id = str(identity.get("native_id", ""))
            source_refs = {
                source_id,
                "source:" + native_id,
                "source:" + str(source.get("slug_id", native_id)),
            }
            for reference in source_refs:
                registry[reference] = {
                    "kind": "source",
                    "source_id": source_id,
                    "review_domains": frozenset({"linguistic_cultural"}),
                }
            if source.get("license") and source.get("permitted_use"):
                for reference in {
                    "license:" + native_id,
                    "rights:" + native_id,
                    "hapa://hapa.language/license/" + native_id,
                    "hapa://hapa.language/rights/" + native_id,
                }:
                    registry[reference] = {
                        "kind": "rights",
                        "source_id": source_id,
                        "review_domains": frozenset(
                            {"linguistic_cultural", "rights_provenance"}
                        ),
                    }
        for claim_set in self._claims.values():
            for claim in claim_set["claims"]:
                claim_id = str(claim["identity"]["global_id"])
                registry["evidence:" + claim_id] = {
                    "kind": "claim",
                    "source_id": None,
                    "review_domains": frozenset({"linguistic_cultural"}),
                }
        latest_public: Dict[str, Mapping[str, Any]] = {}
        ambiguous_public = set()
        for event in self.storage.events("public"):
            projection = event.get("payload", {}).get("projection", {})
            if projection.get("object_type") not in {
                LEARNING_AGGREGATE_OBJECT_TYPE,
                LESSON_REVISION_OBJECT_TYPE,
            }:
                continue
            object_id = projection.get("object_id")
            version = projection.get("version")
            if (
                not isinstance(object_id, str)
                or not object_id
                or isinstance(version, bool)
                or not isinstance(version, int)
                or version < 1
                or event.get("aggregate_id") != object_id
                or event.get("aggregate_type") != projection.get("object_type")
                or event.get("aggregate_version") != version
            ):
                continue
            prior = latest_public.get(object_id)
            if prior is None:
                latest_public[object_id] = event
                continue
            prior_version = prior.get("payload", {}).get("projection", {}).get(
                "version"
            )
            if version == prior_version:
                ambiguous_public.add(object_id)
            elif isinstance(prior_version, int) and version > prior_version:
                latest_public[object_id] = event
        for object_id, event in latest_public.items():
            if object_id in ambiguous_public:
                continue
            projection = event["payload"]["projection"]
            object_type = projection["object_type"]
            state = projection.get("state")
            row = self.storage.projection("public", object_id)
            if (
                not isinstance(state, Mapping)
                or row is None
                or row.get("object_type") != object_type
                or row.get("object_version") != projection["version"]
                or row.get("source_event_id") != event.get("event_id")
                or row.get("state") != state
            ):
                continue
            eligible = False
            if object_type == LEARNING_AGGREGATE_OBJECT_TYPE:
                eligible = self._aggregate_is_current(state)
            elif object_type == LESSON_REVISION_OBJECT_TYPE:
                aggregate_id = state.get("aggregate_id")
                aggregate = (
                    self.storage.projection("public", aggregate_id)
                    if isinstance(aggregate_id, str)
                    else None
                )
                eligible = bool(
                    state.get("status") == "reviewed_accepted"
                    and state.get("accepted_for_later_learners") is True
                    and aggregate is not None
                    and aggregate.get("object_type")
                    == LEARNING_AGGREGATE_OBJECT_TYPE
                    and state.get("aggregate_version")
                    == aggregate.get("object_version")
                    and self._aggregate_is_current(aggregate.get("state", {}))
                )
            if not eligible:
                continue
            for value in (event.get("event_id"), event.get("aggregate_id")):
                if isinstance(value, str) and value:
                    registry["evidence:" + value] = {
                        "kind": "pedagogical",
                        "source_id": None,
                        "review_domains": frozenset(
                            {"pedagogical_effectiveness"}
                        ),
                    }
        return registry

    def _governance_evidence_inventory(self) -> List[Dict[str, Any]]:
        rows = []
        for source_id, source in sorted(self._sources.items()):
            native_id = str(source["identity"]["native_id"])
            rights_recorded = bool(
                source.get("license") and source.get("permitted_use")
            )
            rows.append(
                {
                    "source_id": source_id,
                    "license_marker": "license:" + native_id,
                    "rights_recorded": rights_recorded,
                    "review_domains": (
                        ["linguistic_cultural", "rights_provenance"]
                        if rights_recorded
                        else ["linguistic_cultural"]
                    ),
                }
            )
        return rows

    @staticmethod
    def _governance_review_domain(actor: Any) -> str:
        authority = actor.get("declared_authority") if isinstance(actor, Mapping) else None
        review_domain = (
            authority.get("review_domain") if isinstance(authority, Mapping) else None
        )
        if review_domain not in GOVERNANCE_REVIEW_DOMAINS:
            raise ServiceError(
                "invalid_review_domain",
                "review_domain must use a supported governance evidence lane",
                400,
            )
        return str(review_domain)

    def _validate_governance_action_lane(
        self, action: Mapping[str, Any], *, stored: bool = False
    ) -> str:
        try:
            review_domain = self._governance_review_domain(action.get("actor"))
        except ServiceError as exc:
            if stored:
                raise ServiceError(
                    "governance_history_invalid",
                    "stored evidence-review action has an invalid adapter evidence lane",
                    500,
                ) from exc
            raise
        action_name = action.get("action")
        if (
            action_name == "attest"
            and review_domain != GOVERNANCE_ATTESTATION_DOMAIN
        ) or (
            action_name == "accept_for_teaching"
            and review_domain != GOVERNANCE_TEACHING_ACCEPTANCE_DOMAIN
        ):
            if stored:
                raise ServiceError(
                    "governance_history_invalid",
                    "stored evidence-review action violates its adapter evidence lane",
                    500,
                )
            raise ServiceError(
                "review_domain_action_mismatch",
                (
                    "Claim validation facets require the linguistic_cultural evidence lane"
                    if action_name == "attest"
                    else "teaching acceptance requires linguistic-cultural review and same-source rights evidence"
                ),
                409,
            )
        return review_domain

    def _validate_governance_evidence(self, action: Mapping[str, Any]) -> None:
        review_domain = self._validate_governance_action_lane(action)
        action_name = action.get("action")
        registry = self._governance_evidence_registry()
        references = list(action.get("evidence_ids", []))
        missing = sorted(reference for reference in references if reference not in registry)
        if missing:
            raise ServiceError(
                "evidence_not_registered",
                "review action references evidence absent from the local registry",
                409,
            )
        mismatched = sorted(
            reference
            for reference in references
            if review_domain not in registry[reference]["review_domains"]
        )
        if mismatched:
            raise ServiceError(
                "evidence_review_domain_mismatch",
                "review evidence is not eligible for the declared review_domain",
                409,
            )
        known_claim_ids = {
            claim["identity"]["global_id"]
            for claim_set in self._claims.values()
            for claim in claim_set["claims"]
        }
        competing = set(action.get("dissent", {}).get("competing_claim_ids", []))
        if competing - known_claim_ids:
            raise ServiceError(
                "related_claim_not_registered",
                "challenge references a Claim absent from committed content",
                409,
            )
        if action_name != "accept_for_teaching":
            return
        evidence_sources = {
            registry[reference]["source_id"]
            for reference in references
            if registry[reference]["kind"] == "source"
        }
        rights_sources = {
            registry[reference]["source_id"]
            for reference in references
            if registry[reference]["kind"] == "rights"
        }
        if not evidence_sources.intersection(rights_sources):
            raise ServiceError(
                "teaching_rights_mismatch",
                "teaching acceptance needs a rights marker for its referenced source",
                409,
            )

    def governance_review_cases(self) -> Dict[str, Any]:
        rows = []
        for review_case_id, events in self._governance_event_groups().items():
            review_case, version = self._governance_rebuild_events(
                review_case_id, events
            )
            rows.append(self._governance_case_payload(review_case, version))
        rows.sort(key=lambda item: item["review_case"]["review_case_id"])
        return {
            "ok": True,
            "count": len(rows),
            "review_cases": rows,
            "evidence_registry": {
                "authority": "local_registered_references_not_truth_verification",
                "sources": self._governance_evidence_inventory(),
            },
        }

    def governance_dry_run(
        self,
        action: str,
        command: Mapping[str, Any],
        idempotency_key: Optional[str] = None,
    ) -> Dict[str, Any]:
        methods = {
            "open": "governance_review_case_open",
            "action": "governance_review_action_append",
        }
        if action not in methods:
            raise ServiceError(
                "invalid_governance_request",
                "governance dry-run action is unsupported",
                400,
            )
        key = (
            self._validated_idempotency_key(idempotency_key)
            if idempotency_key is not None
            else "governance.dry-run." + uuid.uuid4().hex
        )

        def history_fingerprint(service: "HapaLanguageService") -> Dict[str, List[str]]:
            return {
                partition: [str(event.get("digest")) for event in service.storage.events(partition)]
                for partition in ("private", "public")
            }

        with self._mutation_operation_lock():
            original_before = history_fingerprint(self)
            with tempfile.TemporaryDirectory(
                prefix="hapa-language-governance-plan-"
            ) as temporary:
                clone_storage = Storage(temporary)
                for partition in ("private", "public"):
                    source = self.storage.connect(partition)
                    target = clone_storage.connect(partition)
                    try:
                        source.backup(target)
                        target.commit()
                    finally:
                        target.close()
                        source.close()
                clone = HapaLanguageService(
                    data_root=self.data_root,
                    storage=clone_storage,
                    sync_runtime=None,
                )
                clone_before = history_fingerprint(clone)
                result = getattr(clone, methods[action])(command, key)
                clone_after = history_fingerprint(clone)
            original_after = history_fingerprint(self)
        if original_after != original_before:
            raise ServiceError(
                "dry_run_isolation_failed",
                "dry-run could not prove that live history was unchanged",
                500,
            )
        review_case = result["review_case"]
        projection = result["projection"]
        target = review_case["target"]
        return {
            "ok": True,
            "dry_run": True,
            "status": "validated_not_applied",
            "operation": "governance.%s" % action,
            "truth_state": "live_history_unchanged",
            "plan": {
                "target_type": "review_case",
                "target_kind": target["kind"],
                "privacy_class": review_case["privacy_class"],
                "export_class": review_case["export_class"],
                "would_append_events": {
                    partition: len(clone_after[partition])
                    - len(clone_before[partition])
                    for partition in clone_before
                },
                "idempotent_replay": result.get("receipt", {}).get("idempotent")
                is True,
                "next_version": result["resume"]["expected_version"],
                "review_status": projection["status"],
                "terminal": projection["terminal"],
                "teaching_accepted": projection["teaching_accepted"],
            },
        }

    def governance_review_case_open(
        self, command: Mapping[str, Any], idempotency_key: str
    ) -> Dict[str, Any]:
        fields = {"target_kind", "target_id", "target_version", "opened_by"}
        if not isinstance(command, Mapping) or set(command) != fields:
            raise ServiceError(
                "invalid_governance_request",
                "review-case open request must contain the exact target and opener fields",
                400,
            )
        replay = self._replay(
            "governance.review_case_opened", idempotency_key, command
        )
        if replay is not None:
            state = replay["state"]
            case_header = state.get("review_case", {})
            review_case_id = case_header.get("review_case_id")
            version = state.get("version")
            if not isinstance(review_case_id, str) or not isinstance(version, int):
                raise ServiceError(
                    "governance_history_invalid",
                    "stored evidence-review replay is invalid",
                    500,
                )
            review_case, version = self._governance_case_at_version(
                review_case_id, version
            )
            return self._governance_case_payload(
                review_case, version, receipt=replay["receipt"]
            )
        target_kind = self._text(command.get("target_kind"), "target_kind")
        target_id = self._text(command.get("target_id"), "target_id")
        target_version = self._text(command.get("target_version"), "target_version")
        opened_by = self._text(command.get("opened_by"), "opened_by")
        try:
            if target_kind == "claim":
                code, claim = self._governance_claim(target_id, target_version)
                target = make_review_target(
                    kind="claim",
                    target_id=target_id,
                    target_version=target_version,
                    card_id=code,
                    origin_actor_id=claim["author"]["actor_id"],
                    target_snapshot=claim,
                    commit_status="committed_candidate",
                    base_status="candidate",
                    base_scope=claim["scope"],
                    base_validation_facets=claim["validation_facets"],
                    competing_claim_ids=claim["competes_with"],
                )
            elif target_kind == "contribution":
                row = self.storage.projection("private", target_id)
                if row is None or row.get("object_type") != "contribution":
                    raise ServiceError(
                        "contribution_not_found", "contribution target was not found", 404
                    )
                if str(row["object_version"]) != target_version:
                    raise ServiceError(
                        "target_version_mismatch",
                        "contribution target version does not match stored content",
                        409,
                    )
                contribution = copy.deepcopy(dict(row["state"]))
                code = self._code(contribution.get("candidate_code"))
                target = make_review_target(
                    kind="contribution",
                    target_id=target_id,
                    target_version=target_version,
                    card_id=code,
                    origin_actor_id=self._text(
                        contribution.get("author_id"), "author_id"
                    ),
                    target_snapshot=contribution,
                    commit_status="committed_proposal",
                    base_status=self._text(contribution.get("status"), "status"),
                    base_scope=self._governance_contribution_scope(
                        contribution.get("scope")
                    ),
                    base_validation_facets=[],
                    competing_claim_ids=[],
                )
            else:
                raise ServiceError(
                    "invalid_target_kind", "target_kind must be claim or contribution", 400
                )
            review_case = open_review_case(
                target, opened_by=opened_by, opened_at=utc_now()
            )
        except ContractError as exc:
            self._raise_governance_contract(exc)
            raise AssertionError("unreachable")
        try:
            result = self._mutate(
                "governance.review_case_opened",
                idempotency_key,
                review_case["review_case_id"],
                "review_case",
                self._governance_header_state(review_case),
                actor_id=opened_by,
                idempotency_payload=command,
                expected_object_version=0,
            )
        except ServiceError as exc:
            if exc.code == "stale_version":
                raise ServiceError(
                    "review_case_exists",
                    "the exact target version already has a review case",
                    409,
                ) from exc
            raise
        version = int(result["state"]["version"])
        stored_case, version = self._governance_case_at_version(
            review_case["review_case_id"], version
        )
        return self._governance_case_payload(
            stored_case, version, receipt=result["receipt"]
        )

    def governance_review_action_append(
        self, command: Mapping[str, Any], idempotency_key: str
    ) -> Dict[str, Any]:
        fields = {"review_case_id", "expected_version", "action"}
        if not isinstance(command, Mapping) or set(command) != fields:
            raise ServiceError(
                "invalid_governance_request",
                "review action request must contain case, version, and action",
                400,
            )
        replay = self._replay(
            "governance.review_action_appended", idempotency_key, command
        )
        if replay is not None:
            state = replay["state"]
            review_case_id = state.get("review_case_id")
            version = state.get("version")
            if not isinstance(review_case_id, str) or not isinstance(version, int):
                raise ServiceError(
                    "governance_history_invalid",
                    "stored evidence-review replay is invalid",
                    500,
                )
            review_case, version = self._governance_case_at_version(
                review_case_id, version
            )
            return self._governance_case_payload(
                review_case,
                version,
                receipt=replay["receipt"],
                action_key=idempotency_key,
            )
        review_case_id = self._text(command.get("review_case_id"), "review_case_id")
        expected = command.get("expected_version")
        if isinstance(expected, bool) or not isinstance(expected, int) or expected < 1:
            raise ServiceError(
                "invalid_request", "expected_version must be a positive integer", 400
            )
        row = self.storage.projection("private", review_case_id)
        if row is None or row.get("object_type") != "review_case":
            raise ServiceError(
                "review_case_not_found", "review case was not found", 404
            )
        self._expected_version(command, row)
        review_case, _version = self._governance_case_at_version(
            review_case_id, int(row["object_version"])
        )
        action_command = command.get("action")
        try:
            appended = append_review_action(
                review_case,
                action_command,
                idempotency_key=idempotency_key,
                occurred_at=utc_now(),
            )
        except ContractError as exc:
            self._raise_governance_contract(exc)
            raise AssertionError("unreachable")
        try:
            projected = project_review_case(appended["review_case"])
        except ContractError as exc:
            self._raise_governance_contract(exc)
            raise AssertionError("unreachable")
        with self._mutation_operation_lock():
            locked_replay = self._replay(
                "governance.review_action_appended", idempotency_key, command
            )
            if locked_replay is not None:
                locked_state = locked_replay["state"]
                locked_case_id = locked_state.get("review_case_id")
                locked_version = locked_state.get("version")
                if not isinstance(locked_case_id, str) or not isinstance(
                    locked_version, int
                ):
                    raise ServiceError(
                        "governance_history_invalid",
                        "stored evidence-review replay is invalid",
                        500,
                    )
                locked_case, locked_version = self._governance_case_at_version(
                    locked_case_id, locked_version
                )
                return self._governance_case_payload(
                    locked_case,
                    locked_version,
                    receipt=locked_replay["receipt"],
                    action_key=idempotency_key,
                )
            self._validate_governance_evidence(appended["action"])
            result = self._mutate(
                "governance.review_action_appended",
                idempotency_key,
                review_case_id,
                "review_case",
                self._governance_action_state(appended["action"], projected),
                actor_id=appended["action"]["actor"]["actor_id"],
                idempotency_payload=command,
                expected_object_version=int(row["object_version"]),
                _operation_lock_held=True,
            )
        version = int(result["state"]["version"])
        stored_case, version = self._governance_case_at_version(
            review_case_id, version
        )
        return self._governance_case_payload(
            stored_case,
            version,
            receipt=result["receipt"],
            action_key=idempotency_key,
        )

    def governance_curated_view(
        self, command: Mapping[str, Any]
    ) -> Dict[str, Any]:
        fields = {"card_id", "scope", "curator"}
        if not isinstance(command, Mapping) or set(command) != fields:
            raise ServiceError(
                "invalid_governance_request",
                "curated-view request must contain card, scope, and curator",
                400,
            )
        code = self._code(command.get("card_id"))
        self._governance_review_domain(command.get("curator"))
        cases = []
        for review_case_id, events in self._governance_event_groups().items():
            review_case, _version = self._governance_rebuild_events(
                review_case_id, events
            )
            if (
                review_case["target"]["kind"] == "claim"
                and review_case["target"]["card_id"] == code
            ):
                cases.append(review_case)
        try:
            view = build_curated_view(
                card_id=code,
                claims=self._claims[code]["claims"],
                review_cases=cases,
                scope=command.get("scope"),
                curator=command.get("curator"),
                labels=self._cards[code]["labels"],
                generated_at=utc_now(),
            )
        except ContractError as exc:
            self._raise_governance_contract(exc)
            raise AssertionError("unreachable")
        return {"ok": True, "curated_view": view}

    def reviews(self, learner_id: str = "learner:local") -> Dict[str, Any]:
        learner = self._text(learner_id, "learner_id")
        queue = sorted([
            {
                "lesson_id": item["lesson_id"],
                "candidate_code": item["candidate_code"],
                "due_at": item.get("review_due_at"),
                "status": "scheduled",
                "dimensions": list(LESSON_DIMENSIONS),
                "completion_quality": item.get("completion_quality"),
                "truth_state": "private_observation_not_pedagogical_proof",
            }
            for item in self._latest_states("lesson")
            if item.get("learner_id") == learner and item.get("status") == "completed"
        ], key=lambda item: (str(item.get("due_at", "")), str(item.get("lesson_id", ""))))
        return {"ok": True, "count": len(queue), "reviews": queue}

    def contributions(self) -> Dict[str, Any]:
        values = self._latest_states("contribution")
        return {"ok": True, "count": len(values), "contributions": values}

    def contribution_propose(self, command: Mapping[str, Any], idempotency_key: str) -> Dict[str, Any]:
        code = self._code(command.get("card_id"))
        author = self._text(command.get("author_id"), "author_id")
        proposal = command.get("proposal", command.get("content"))
        if not isinstance(proposal, Mapping) or not proposal:
            raise ServiceError("invalid_contribution", "proposal must be a non-empty object", 400)
        if scan_public_payload(proposal):
            raise ServiceError("private_data_in_contribution", "proposal contains private learner data", 400)
        rendered = json.dumps(proposal, sort_keys=True).lower()
        if "accepted_for_teaching" in rendered:
            raise ServiceError("promotion_forbidden", "proposal cannot promote teaching knowledge", 409)
        contribution_id = command.get("contribution_id") or (
            "contribution:" + str(uuid.uuid5(uuid.NAMESPACE_URL, "contribution:" + idempotency_key))
        )
        contribution_id = self._text(contribution_id, "contribution_id")
        state = {
            "contribution_id": contribution_id,
            "candidate_code": code,
            "author_id": author,
            "proposal": copy.deepcopy(dict(proposal)),
            "scope": copy.deepcopy(command.get("scope", {})),
            "source_ids": copy.deepcopy(command.get("source_ids", [])),
            "license": command.get("license", "unspecified_review_required"),
            "status": "proposed",
            "accepted_for_teaching": False,
            "review": None,
            "created_at": utc_now(),
        }
        result = self._mutate("contribution.proposed", idempotency_key, contribution_id, "contribution", state, actor_id=author, idempotency_payload=command)
        result["contribution"] = result.pop("state")
        return result

    def contribution_review(self, command: Mapping[str, Any], idempotency_key: str) -> Dict[str, Any]:
        replay = self._replay("contribution.reviewed", idempotency_key, command)
        if replay is not None:
            replay["contribution"] = replay.pop("state")
            return replay
        contribution_id = self._text(command.get("contribution_id"), "contribution_id")
        reviewer = self._text(command.get("reviewer_id"), "reviewer_id")
        decision = self._text(command.get("decision"), "decision")
        if decision not in {"accept", "revise", "reject"}:
            raise ServiceError("invalid_review", "review decision is unsupported", 400)
        row = self.storage.projection("private", contribution_id)
        if row is None or row.get("object_type") != "contribution":
            raise ServiceError("contribution_not_found", "contribution was not found", 404)
        self._expected_version(command, row)
        state = copy.deepcopy(row["state"])
        if state.get("status") not in {"proposed", "revision_requested"}:
            raise ServiceError("contribution_not_reviewable", "contribution is not reviewable", 409)
        if decision == "accept" and reviewer == state.get("author_id"):
            raise ServiceError("self_review_forbidden", "an author cannot accept their own proposal", 409)
        state["status"] = {"accept": "reviewed_candidate", "revise": "revision_requested", "reject": "rejected"}[decision]
        state["accepted_for_teaching"] = False
        state["review"] = {
            "reviewer_id": reviewer,
            "decision": decision,
            "note": str(command.get("note", "")),
            "reviewed_at": utc_now(),
            "authority": "proposal_review_only",
        }
        result = self._mutate(
            "contribution.reviewed",
            idempotency_key,
            contribution_id,
            "contribution",
            state,
            actor_id=reviewer,
            idempotency_payload=command,
            expected_object_version=int(row["object_version"]),
        )
        result["contribution"] = result.pop("state")
        return result

    def verify_events(self) -> Dict[str, Any]:
        private = self.storage.verify_chains("private")
        public = self.storage.verify_chains(
            "public", verifier=self._identity_signer
        )
        return {
            "ok": private["ok"] and public["ok"],
            "status": "verified" if private["ok"] and public["ok"] else "invalid",
            "partitions": {"private": private, "public": public},
        }

    def export_jsonld(self, identifiers: Optional[List[str]] = None) -> Dict[str, Any]:
        codes = sorted(self._cards) if not identifiers else sorted({self._code(item) for item in identifiers})
        generated = utc_now()
        bundle = build_jsonld_bundle(
            bundle_id="urn:hapa:language:export:" + sha256_hex("|".join(codes)),
            generated_at=generated,
            cards=[self._cards[code] for code in codes],
            graphs=[self._graphs[code] for code in codes],
            claim_sets=[self._claims[code] for code in codes],
            source_registry=self._source_registry,
            provenance={
                "custody": "read_only_projection",
                "truth_state": "candidate_not_accepted_for_teaching",
            },
        )
        return {"ok": True, "status": "exported_projection", "bundle": bundle}

    def verify_jsonld_import(self, command: Mapping[str, Any]) -> Dict[str, Any]:
        if command.get("dry_run") is not True:
            raise ServiceError("dry_run_required", "import verification requires dry_run=true", 400)
        try:
            imported = import_jsonld_bundle(command.get("bundle"))
        except (ContractError, TypeError, ValueError) as exc:
            raise ServiceError("invalid_interchange", "JSON-LD bundle verification failed", 400) from exc
        return {
            "ok": True,
            "dry_run": True,
            "status": "verified_not_imported",
            "counts": {key: len(imported[key]) for key in ("cards", "graphs", "claims", "sources")},
            "truth_state": "no_mutation",
        }

    def _sync_call(
        self, action: str, command: Optional[Mapping[str, Any]] = None
    ) -> Dict[str, Any]:
        try:
            return self.sync_runtime.dispatch(action, command or {})
        except SyncRuntimeError as exc:
            raise ServiceError(exc.code, exc.message, exc.status) from exc
        except ServiceError:
            raise
        except Exception as exc:
            raise ServiceError(
                "peer_sync_failed", "peer sync operation failed", 503
            ) from exc

    @staticmethod
    def _sync_request(
        command: Mapping[str, Any], *, allow_dry_run: bool
    ) -> Tuple[Dict[str, Any], bool]:
        if not isinstance(command, Mapping):
            raise ServiceError("invalid_request", "sync command must be an object", 400)
        request = copy.deepcopy(dict(command))
        dry_run = request.pop("dry_run", False)
        if not isinstance(dry_run, bool):
            raise ServiceError("invalid_request", "dry_run must be a boolean", 400)
        if dry_run and not allow_dry_run:
            raise ServiceError(
                "invalid_request", "dry_run is unsupported for this sync action", 400
            )
        return request, dry_run

    def _sync_mutation(
        self, action: str, command: Mapping[str, Any], idempotency_key: str
    ) -> Dict[str, Any]:
        request, dry_run = self._sync_request(command, allow_dry_run=True)
        if action == "init":
            request.setdefault("metadata", {})
        if action in {"select", "pull"}:
            request.setdefault("max_blocks", None)
        if dry_run:
            try:
                return self.sync_runtime.plan(action, request)
            except SyncRuntimeError as exc:
                raise ServiceError(exc.code, exc.message, exc.status) from exc
            except Exception as exc:
                raise ServiceError(
                    "peer_sync_failed", "peer sync operation failed", 503
                ) from exc
        key = self._validated_idempotency_key(idempotency_key)
        operation = "sync.%s" % action
        object_id = "sync-operation:" + str(
            uuid.uuid5(uuid.NAMESPACE_URL, "hapa-language:%s:%s" % (operation, key))
        )
        with self._mutation_lock:
            replay = self._replay(operation, key, request)
            if replay is not None:
                state = replay.get("state")
                if not isinstance(state, Mapping) or not isinstance(
                    state.get("result"), Mapping
                ):
                    raise ServiceError(
                        "sync_receipt_unavailable",
                        "stored sync operation receipt is unavailable",
                        503,
                    )
                result = copy.deepcopy(dict(state["result"]))
                result["idempotent"] = True
                return result
            result = self._sync_call(action, request)
            self._mutate(
                operation,
                key,
                object_id,
                "sync_operation_receipt",
                {"result": copy.deepcopy(result)},
                actor_id="local-operator",
                idempotency_payload=request,
            )
            return result

    def sync_status(self, event_id: Optional[str] = None) -> Dict[str, Any]:
        command = {} if event_id is None else {"event_id": event_id}
        return self._sync_call("status", command)

    def sync_doctor(self) -> Dict[str, Any]:
        return self._sync_call("doctor")

    def sync_init(
        self, command: Mapping[str, Any], idempotency_key: str
    ) -> Dict[str, Any]:
        return self._sync_mutation("init", command, idempotency_key)

    def sync_catalog(self, command: Mapping[str, Any]) -> Dict[str, Any]:
        request, _dry_run = self._sync_request(command, allow_dry_run=False)
        return self._sync_call("catalog", request)

    def sync_select(
        self, command: Mapping[str, Any], idempotency_key: str
    ) -> Dict[str, Any]:
        return self._sync_mutation("select", command, idempotency_key)

    def sync_append(
        self, command: Mapping[str, Any], idempotency_key: str
    ) -> Dict[str, Any]:
        return self._sync_mutation("append", command, idempotency_key)

    def sync_verify(self, command: Mapping[str, Any]) -> Dict[str, Any]:
        request, _dry_run = self._sync_request(command, allow_dry_run=False)
        return self._sync_call("verify", request)

    def sync_inspect(self, command: Mapping[str, Any]) -> Dict[str, Any]:
        request, _dry_run = self._sync_request(command, allow_dry_run=False)
        return self._sync_call("inspect", request)

    def sync_push(
        self, command: Mapping[str, Any], idempotency_key: str
    ) -> Dict[str, Any]:
        return self._sync_mutation("push", command, idempotency_key)

    def sync_pull(
        self, command: Mapping[str, Any], idempotency_key: str
    ) -> Dict[str, Any]:
        return self._sync_mutation("pull", command, idempotency_key)

    def _recovery_context(self) -> Dict[str, Any]:
        """Assemble only independently observed recovery capability facts."""

        context = unknown_recovery_context()
        try:
            doctor = self.sync_doctor()
        except ServiceError:
            return context
        if doctor.get("available") is True and doctor.get("status") == "available":
            context["resident"]["status"] = "available"
        elif doctor.get("available") is False and doctor.get("status") in {
            "degraded",
            "unavailable",
        }:
            context["resident"]["status"] = "unavailable"
        return context

    @staticmethod
    def _recovery_service_error(error: BaseException) -> RecoveryServiceError:
        payload = recovery_error_payload(error)
        code = payload["error"]["code"]
        if code in {"snapshot_not_found", "operation_not_found"}:
            status = 404
        elif code in {
            "idempotency_conflict",
            "rebase_target_unavailable",
            "replica_version_conflict",
            "snapshot_discarded",
            "snapshot_not_verifiable",
            "snapshot_not_verified",
        }:
            status = 409
        elif isinstance(error, RecoveryError):
            status = 400
        elif isinstance(error, PeerSnapshotConflict):
            status = 409
        elif isinstance(error, PeerSnapshotError):
            status = 503
        else:
            status = 500
        return RecoveryServiceError(payload, status)

    @staticmethod
    def _recovery_command_body(
        operation: str,
        command: Mapping[str, Any],
        idempotency_key: str,
    ) -> Dict[str, Any]:
        if not isinstance(command, Mapping):
            raise RecoveryError("command_fields")
        fields = {
            "schema_version",
            "replica_id",
            "expected_replica_version",
        }
        if operation in {"verify", "materialize", "discard"}:
            fields.add("snapshot_digest")
        elif operation == "rebase":
            fields.update({"snapshot_digest", "target_snapshot_digest"})
        elif operation == "retry":
            fields.add("prior_operation_id")
        else:
            raise RecoveryError("command_operation")
        if set(command) != fields or command.get("schema_version") != PEER_SNAPSHOT_COMMAND_SCHEMA:
            raise RecoveryError("command_fields")
        return build_recovery_command(
            operation,
            idempotency_key=idempotency_key,
            replica_id=command.get("replica_id"),
            expected_replica_version=command.get("expected_replica_version"),
            snapshot_digest=command.get("snapshot_digest"),
            target_snapshot_digest=command.get("target_snapshot_digest"),
            prior_operation_id=command.get("prior_operation_id"),
        )

    def recovery_status(self) -> Dict[str, Any]:
        try:
            return {
                "ok": True,
                "recovery": self.recovery_center.status(
                    context=self._recovery_context()
                ),
            }
        except (RecoveryError, PeerSnapshotError) as exc:
            raise self._recovery_service_error(exc) from exc

    def recovery_snapshots(self) -> Dict[str, Any]:
        result = self.recovery_status()["recovery"]
        return {
            "ok": True,
            "schema_version": result["schema_version"],
            "context": result["context"],
            "counts": result["counts"],
            "records": result["records"],
            "projection_digest": result["projection_digest"],
        }

    def recovery_snapshot(self, snapshot_digest: str) -> Dict[str, Any]:
        try:
            return {
                "ok": True,
                "record": self.recovery_center.detail(
                    snapshot_digest,
                    context=self._recovery_context(),
                ),
            }
        except (RecoveryError, PeerSnapshotError) as exc:
            raise self._recovery_service_error(exc) from exc

    def recovery_plan(
        self,
        operation: str,
        command: Mapping[str, Any],
        idempotency_key: str,
    ) -> Dict[str, Any]:
        """Validate a CLI recovery command without touching peer-cache state."""

        try:
            normalized = self._recovery_command_body(
                operation, command, idempotency_key
            )
        except (RecoveryError, PeerSnapshotError) as exc:
            raise self._recovery_service_error(exc) from exc
        return {
            "ok": True,
            "dry_run": True,
            "status": "validated_not_applied",
            "command": normalized,
            "effects": {
                "peer_snapshot_command_recorded": False,
                "sync_started": False,
                "network_attempted": False,
                "recommendations_changed": False,
                "learner_ledger_changed": False,
                "publication_intent_changed": False,
                "peer_acknowledgement_changed": False,
            },
        }

    def recovery_dispatch(
        self,
        operation: str,
        command: Mapping[str, Any],
        idempotency_key: str,
    ) -> Dict[str, Any]:
        try:
            normalized = self._recovery_command_body(
                operation, command, idempotency_key
            )
            return {"ok": True, "dispatch": self.recovery_center.dispatch(normalized)}
        except (RecoveryError, PeerSnapshotError) as exc:
            raise self._recovery_service_error(exc) from exc

    def backup_status(self) -> Dict[str, Any]:
        root = self.backup_manager.backup_root
        if root.is_symlink() or (root.exists() and not root.is_dir()):
            return {
                "ok": True,
                "available": False,
                "status": "unavailable",
                "reason": "unsafe_backup_root",
                "backup_count": 0,
                "last_backup": None,
                "contains_private_data": True,
                "protection": "plaintext-owner-selected-copy",
                "restore_mode": "verified_dry_run_only_while_service_is_live",
            }
        candidates: Dict[str, Dict[str, Any]] = {}
        invalid_paths = set()
        if root.is_dir():
            try:
                managed_paths = list(root.iterdir())
            except OSError as exc:
                raise ServiceError(
                    "backup_unavailable", "backup inventory could not be read", 503
                ) from exc
            for candidate in managed_paths:
                if candidate.name.startswith("."):
                    continue
                try:
                    verification = self.backup_manager.verify(
                        candidate, require_public_signatures=False
                    )
                except (BackupError, OSError, sqlite3.Error):
                    verification = {"ok": False}
                key = str(candidate.absolute())
                if verification.get("ok"):
                    candidates[key] = {
                        "path": key,
                        "created_at": verification.get("manifest", {}).get("created_at"),
                        "source": "managed",
                    }
                elif candidate.exists() or candidate.is_symlink():
                    invalid_paths.add(key)
        for receipt in self._latest_states("backup_receipt"):
            raw_path = receipt.get("path")
            if not isinstance(raw_path, str) or not raw_path:
                continue
            path = Path(raw_path).expanduser().absolute()
            key = str(path)
            if key in candidates:
                candidates[key]["source"] = "managed_receipt"
                continue
            try:
                verification = self.backup_manager.verify(
                    path, require_public_signatures=False
                )
            except (BackupError, OSError, sqlite3.Error):
                verification = {"ok": False}
            if verification.get("ok"):
                candidates[key] = {
                    "path": key,
                    "created_at": (
                        receipt.get("created_at")
                        or verification.get("manifest", {}).get("created_at")
                    ),
                    "source": "receipt",
                }
            else:
                invalid_paths.add(key)
        backups = sorted(
            candidates.values(),
            key=lambda item: (str(item.get("created_at") or ""), item["path"]),
        )
        return {
            "ok": True,
            "available": True,
            "status": "available",
            "backup_count": len(backups),
            "managed_backup_count": sum(
                item["source"] in {"managed", "managed_receipt"} for item in backups
            ),
            "receipt_backup_count": sum(
                item["source"] in {"receipt", "managed_receipt"} for item in backups
            ),
            "invalid_backup_count": len(invalid_paths),
            "last_backup": backups[-1]["path"] if backups else None,
            "last_backup_created_at": backups[-1].get("created_at") if backups else None,
            "contains_private_data": True,
            "protection": "plaintext-owner-selected-copy",
            "restore_mode": "verified_dry_run_only_while_service_is_live",
        }

    @contextmanager
    def _backup_operation_lock(self) -> Iterator[None]:
        """Serialize physical bundle creation across threads and processes."""

        path = self.state_root / ".backup-operation.lock"
        flags = os.O_RDWR | os.O_CREAT
        if hasattr(os, "O_NOFOLLOW"):
            flags |= os.O_NOFOLLOW
        descriptor: Optional[int] = None
        try:
            descriptor = os.open(str(path), flags, 0o600)
            os.fchmod(descriptor, 0o600)
            fcntl.flock(descriptor, fcntl.LOCK_EX)
        except OSError as exc:
            if descriptor is not None:
                os.close(descriptor)
            raise ServiceError(
                "backup_unavailable", "backup operation lock is unavailable", 503
            ) from exc
        try:
            yield
        finally:
            try:
                fcntl.flock(descriptor, fcntl.LOCK_UN)
            finally:
                os.close(descriptor)

    @staticmethod
    def _backup_command(command: Mapping[str, Any], allowed: set) -> Dict[str, Any]:
        if not isinstance(command, Mapping):
            raise ServiceError("invalid_request", "backup command must be an object", 400)
        result = dict(command)
        unexpected = set(result).difference(allowed)
        if unexpected:
            raise ServiceError(
                "invalid_request", "backup command contains unsupported fields", 400
            )
        return result

    @staticmethod
    def _backup_path(value: Any) -> str:
        if not isinstance(value, str) or not value.strip() or "\x00" in value:
            raise ServiceError("invalid_request", "backup path must be a non-empty string", 400)
        if len(value) > 4096:
            raise ServiceError("invalid_request", "backup path is too long", 400)
        try:
            selected = Path(value.strip()).expanduser().absolute()
            if selected.is_symlink():
                raise ServiceError(
                    "invalid_request", "backup path cannot be a symbolic link", 400
                )
            return str(selected.resolve(strict=False))
        except OSError as exc:
            raise ServiceError("invalid_request", "backup path is invalid", 400) from exc

    @staticmethod
    def _backup_result(replay: Dict[str, Any]) -> Dict[str, Any]:
        state = copy.deepcopy(dict(replay.get("state", {})))
        state["ok"] = True
        state["receipt"] = copy.deepcopy(replay["receipt"])
        return state

    def backup_create(
        self, command: Mapping[str, Any], idempotency_key: str
    ) -> Dict[str, Any]:
        request = self._backup_command(
            command,
            {"destination", "dry_run", "acknowledge_private_plaintext"},
        )
        destination = request.get("destination")
        if destination is not None:
            destination = self._backup_path(destination)
            request["destination"] = destination
        dry_run = request.get("dry_run", False)
        if not isinstance(dry_run, bool):
            raise ServiceError("invalid_request", "dry_run must be a boolean", 400)
        acknowledged = request.get("acknowledge_private_plaintext", False)
        if not isinstance(acknowledged, bool):
            raise ServiceError(
                "invalid_request", "acknowledge_private_plaintext must be a boolean", 400
            )
        # Canonicalize adapter defaults before deriving the idempotency digest so
        # an omitted API default and an explicit CLI default are the same command.
        request["dry_run"] = dry_run
        request["acknowledge_private_plaintext"] = acknowledged
        if dry_run:
            try:
                eligibility = self.backup_manager.validate_destination(destination)
            except (BackupError, OSError) as exc:
                raise ServiceError(
                    "backup_error", "backup destination is not eligible", 409
                ) from exc
            return {
                "ok": True,
                "dry_run": True,
                "status": "validated_not_applied",
                "operation": "backup.create",
                "destination": destination,
                "contains_private_data": True,
                "protection": "plaintext-owner-selected-copy",
                "truth_state": "live_databases_unchanged",
                "eligibility": eligibility,
            }
        key = self._validated_idempotency_key(idempotency_key)
        if acknowledged is not True:
            raise ServiceError(
                "backup_acknowledgement_required",
                "creating a plaintext backup requires explicit private-data acknowledgement",
                400,
            )
        event_uuid = uuid.uuid5(
            uuid.NAMESPACE_URL, "hapa-language:backup.created:%s" % key
        )
        operation_id = "urn:hapa:language:event:" + str(event_uuid)
        physical_destination = destination or str(
            self.backup_manager.backup_root / ("backup-" + str(event_uuid))
        )
        with self._mutation_operation_lock(), self._backup_operation_lock():
            replay = self._replay("backup.created", key, request)
            if replay is not None:
                return self._backup_result(replay)
            try:
                physical_path = Path(physical_destination)
                if physical_path.exists():
                    verification = self.backup_manager.verify(
                        physical_path, require_public_signatures=False
                    )
                    if not verification.get("ok"):
                        raise BackupError(
                            "deterministic backup reservation is invalid"
                        )
                    manifest = verification["manifest"]
                    if manifest.get("operation_id") != operation_id:
                        raise BackupError(
                            "backup destination belongs to a different operation"
                        )
                    created = {
                        "ok": True,
                        "backup_id": verification["backup_id"],
                        "path": str(physical_path),
                        "manifest_digest": verification["manifest_digest"],
                        "contains_private_data": True,
                        "protection": "plaintext-owner-selected-copy",
                        "databases": copy.deepcopy(manifest["databases"]),
                        "created_at": manifest.get("created_at"),
                        "operation_id": operation_id,
                    }
                else:
                    created = self.backup_manager.create(
                        physical_destination, operation_id=operation_id
                    )
            except (BackupError, OSError, sqlite3.Error) as exc:
                raise ServiceError(
                    "backup_error", "backup could not be created", 409
                ) from exc
            state = copy.deepcopy(created)
            state["status"] = "created"
            mutation = self._mutate(
                "backup.created",
                key,
                str(created["backup_id"]),
                "backup_receipt",
                state,
                idempotency_payload=request,
                _operation_lock_held=True,
            )
            return self._backup_result(mutation)

    def backup_verify(self, command: Mapping[str, Any]) -> Dict[str, Any]:
        request = self._backup_command(command, {"path"})
        path = self._backup_path(request.get("path"))
        try:
            return self.backup_manager.verify(path)
        except (BackupError, OSError, sqlite3.Error) as exc:
            raise ServiceError("backup_error", "backup could not be verified", 409) from exc

    def backup_restore(self, command: Mapping[str, Any]) -> Dict[str, Any]:
        request = self._backup_command(command, {"path", "dry_run"})
        path = self._backup_path(request.get("path"))
        if request.get("dry_run") is not True:
            raise ServiceError(
                "dry_run_required",
                "restore through a live adapter requires dry_run=true",
                400,
            )
        verification = self.backup_verify({"path": path})
        return {
            "ok": verification.get("ok") is True,
            "dry_run": True,
            "status": (
                "verified_not_restored"
                if verification.get("ok") is True
                else "restore_ineligible"
            ),
            "truth_state": "live_databases_unchanged",
            "verification": verification,
        }

    @staticmethod
    def _raise_data_foundation_error(exc: Exception) -> None:
        from .data_foundation_service import translate_data_foundation_error

        translated = translate_data_foundation_error(exc)
        raise ServiceError(
            translated.code, translated.message, translated.status
        ) from exc

    def _data_foundation(self) -> Any:
        from .data_foundation_service import DataFoundationService

        return DataFoundationService(self)

    def data_foundation_status(self) -> Dict[str, Any]:
        try:
            return self._data_foundation().status()
        except Exception as exc:
            self._raise_data_foundation_error(exc)

    def data_foundation_hybrid_projection(self) -> Dict[str, Any]:
        try:
            return self._data_foundation().hybrid_projection_status()
        except Exception as exc:
            self._raise_data_foundation_error(exc)

    def data_foundation_capacity_reservations(self) -> Dict[str, Any]:
        """Return the read-only path/process/idempotency-redacted lease ledger."""

        from .capacity_reservations import (
            CapacityReservationCoordinator,
            CapacityReservationError,
            capacity_control_root,
        )

        try:
            return CapacityReservationCoordinator(capacity_control_root()).status(
                self.state_root
            )
        except CapacityReservationError as exc:
            raise ServiceError(
                exc.code,
                "capacity reservation status is unavailable",
                503,
            ) from exc

    def data_foundation_current_refresh(self) -> Dict[str, Any]:
        try:
            return self._data_foundation().current_refresh_status()
        except Exception as exc:
            self._raise_data_foundation_error(exc)

    def data_foundation_wiktionary_acquisition(self) -> Dict[str, Any]:
        """Return the redacted, read-only exact-lock acquisition projection."""

        from .wiktionary_acquisition import (
            WiktionaryAcquirer,
            WiktionaryAcquisitionError,
        )

        try:
            return WiktionaryAcquirer(self.state_root, create=False).status()
        except WiktionaryAcquisitionError as exc:
            raise ServiceError(exc.code, exc.message, exc.status) from exc
        except Exception as exc:
            raise ServiceError(
                "wiktionary_acquisition_unavailable",
                "Wiktionary acquisition status is unavailable",
                503,
            ) from exc

    def data_foundation_source_locks(self) -> Dict[str, Any]:
        try:
            return self._data_foundation().source_locks_status()
        except Exception as exc:
            self._raise_data_foundation_error(exc)

    def _current_refresh_jobs(self) -> Any:
        from .current_refresh_jobs import CurrentRefreshJobManager

        with self._current_refresh_job_lock:
            if self._current_refresh_job_manager is None:
                self._current_refresh_job_manager = CurrentRefreshJobManager(
                    self.state_root
                )
            return self._current_refresh_job_manager

    @staticmethod
    def _raise_current_refresh_job_error(exc: Exception) -> None:
        from .current_refresh_jobs import CurrentRefreshJobError

        if isinstance(exc, CurrentRefreshJobError):
            raise ServiceError(exc.code, exc.message, exc.status) from exc
        raise ServiceError(
            "current_refresh_job_unavailable",
            "current-refresh job operation is unavailable",
            503,
        ) from exc

    def current_refresh_jobs(self, *, limit: int = 50) -> Dict[str, Any]:
        try:
            return self._current_refresh_jobs().list_jobs(limit=limit)
        except Exception as exc:
            self._raise_current_refresh_job_error(exc)

    def current_refresh_job(self, job_id: str) -> Dict[str, Any]:
        try:
            return self._current_refresh_jobs().job(job_id)
        except Exception as exc:
            self._raise_current_refresh_job_error(exc)

    def current_refresh_job_submit(
        self,
        command: Mapping[str, Any],
        idempotency_key: Optional[str],
        *,
        start_worker: bool = False,
    ) -> Dict[str, Any]:
        try:
            manager = self._current_refresh_jobs()
            result = manager.submit(command, idempotency_key)
            if start_worker and result.get("dry_run") is not True:
                manager.start()
            return result
        except Exception as exc:
            self._raise_current_refresh_job_error(exc)

    def current_refresh_job_action(
        self,
        job_id: str,
        command: Mapping[str, Any],
        idempotency_key: Optional[str],
        *,
        start_worker: bool = False,
    ) -> Dict[str, Any]:
        try:
            manager = self._current_refresh_jobs()
            result = manager.control(job_id, command, idempotency_key)
            if (
                start_worker
                and command.get("dry_run") is not True
                and command.get("action") in {"resume", "recover"}
            ):
                manager.start()
            return result
        except Exception as exc:
            self._raise_current_refresh_job_error(exc)

    def current_refresh_worker_once(self) -> Dict[str, Any]:
        try:
            return self._current_refresh_jobs().run_once()
        except Exception as exc:
            self._raise_current_refresh_job_error(exc)

    def start_current_refresh_worker_if_present(self) -> Dict[str, Any]:
        """Resume only an already-present ledger; a clean server start stays inert."""

        try:
            manager = self._current_refresh_jobs()
            listing = manager.list_jobs(limit=1)
            if listing.get("total", 0) < 1:
                return {"ok": True, "status": "no_job_ledger"}
            return manager.start()
        except Exception as exc:
            self._raise_current_refresh_job_error(exc)

    def stop_current_refresh_worker(self) -> None:
        with self._current_refresh_job_lock:
            manager = self._current_refresh_job_manager
        if manager is not None:
            manager.stop()

    def _wiktionary_acquisition_jobs(self) -> Any:
        from .wiktionary_acquisition_jobs import WiktionaryAcquisitionJobManager

        with self._wiktionary_acquisition_job_lock:
            if self._wiktionary_acquisition_job_manager is None:
                self._wiktionary_acquisition_job_manager = (
                    WiktionaryAcquisitionJobManager(self.state_root)
                )
            return self._wiktionary_acquisition_job_manager

    @staticmethod
    def _raise_wiktionary_acquisition_job_error(exc: Exception) -> None:
        from .wiktionary_acquisition_jobs import WiktionaryAcquisitionJobError

        if isinstance(exc, WiktionaryAcquisitionJobError):
            raise ServiceError(exc.code, exc.message, exc.status) from exc
        raise ServiceError(
            "wiktionary_acquisition_job_unavailable",
            "Wiktionary acquisition job operation is unavailable",
            503,
        ) from exc

    def wiktionary_acquisition_jobs(self, *, limit: int = 50) -> Dict[str, Any]:
        try:
            return self._wiktionary_acquisition_jobs().list_jobs(limit=limit)
        except Exception as exc:
            self._raise_wiktionary_acquisition_job_error(exc)

    def wiktionary_acquisition_job(self, job_id: str) -> Dict[str, Any]:
        try:
            return self._wiktionary_acquisition_jobs().job(job_id)
        except Exception as exc:
            self._raise_wiktionary_acquisition_job_error(exc)

    def wiktionary_acquisition_job_submit(
        self,
        command: Mapping[str, Any],
        idempotency_key: Optional[str],
        *,
        start_worker: bool = False,
    ) -> Dict[str, Any]:
        try:
            manager = self._wiktionary_acquisition_jobs()
            result = manager.submit(command, idempotency_key)
            if start_worker and result.get("dry_run") is not True:
                manager.start()
            return result
        except Exception as exc:
            self._raise_wiktionary_acquisition_job_error(exc)

    def wiktionary_acquisition_job_action(
        self,
        job_id: str,
        command: Mapping[str, Any],
        idempotency_key: Optional[str],
        *,
        start_worker: bool = False,
    ) -> Dict[str, Any]:
        try:
            manager = self._wiktionary_acquisition_jobs()
            result = manager.control(job_id, command, idempotency_key)
            if (
                start_worker
                and command.get("dry_run") is not True
                and command.get("action") in {"resume", "recover"}
            ):
                manager.start()
            return result
        except Exception as exc:
            self._raise_wiktionary_acquisition_job_error(exc)

    def wiktionary_acquisition_worker_once(self) -> Dict[str, Any]:
        try:
            return self._wiktionary_acquisition_jobs().run_once()
        except Exception as exc:
            self._raise_wiktionary_acquisition_job_error(exc)

    def start_wiktionary_acquisition_worker_if_present(self) -> Dict[str, Any]:
        """Resume only an existing ledger; a clean server start stays inert."""

        try:
            manager = self._wiktionary_acquisition_jobs()
            listing = manager.list_jobs(limit=1)
            if listing.get("total", 0) < 1:
                return {"ok": True, "status": "no_job_ledger"}
            return manager.start()
        except Exception as exc:
            self._raise_wiktionary_acquisition_job_error(exc)

    def stop_wiktionary_acquisition_worker(self) -> None:
        with self._wiktionary_acquisition_job_lock:
            manager = self._wiktionary_acquisition_job_manager
        if manager is not None:
            manager.stop()

    def data_foundation_catalog(self) -> Dict[str, Any]:
        try:
            return self._data_foundation().catalog()
        except Exception as exc:
            self._raise_data_foundation_error(exc)

    def data_foundation_jobs(self, *, limit: int = 50) -> Dict[str, Any]:
        try:
            return self._data_foundation().jobs(limit=limit)
        except Exception as exc:
            self._raise_data_foundation_error(exc)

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
        try:
            return self._data_foundation().lexicon_search(
                query=query,
                language=language,
                target_language=target_language,
                match=match,
                limit=limit,
                cursor=cursor,
            )
        except Exception as exc:
            self._raise_data_foundation_error(exc)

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
        try:
            return self._data_foundation().opportunities(
                source_language=source_language,
                target_language=target_language,
                truth_status=truth_status,
                review_status=review_status,
                triage_status=triage_status,
                limit=limit,
                cursor=cursor,
            )
        except Exception as exc:
            self._raise_data_foundation_error(exc)

    def opportunity(self, opportunity_id: str) -> Dict[str, Any]:
        try:
            return self._data_foundation().opportunity(opportunity_id)
        except Exception as exc:
            self._raise_data_foundation_error(exc)

    def opportunity_discover(
        self, command: Mapping[str, Any], idempotency_key: Optional[str]
    ) -> Dict[str, Any]:
        try:
            return self._data_foundation().discover(command, idempotency_key)
        except Exception as exc:
            self._raise_data_foundation_error(exc)

    def opportunity_rank(self, command: Mapping[str, Any]) -> Dict[str, Any]:
        try:
            return self._data_foundation().rank(command)
        except Exception as exc:
            self._raise_data_foundation_error(exc)

    def opportunity_triage(
        self,
        opportunity_id: str,
        command: Mapping[str, Any],
        idempotency_key: Optional[str],
    ) -> Dict[str, Any]:
        try:
            return self._data_foundation().triage(
                opportunity_id, command, idempotency_key
            )
        except Exception as exc:
            self._raise_data_foundation_error(exc)

    def opportunity_mark(
        self,
        opportunity_id: str,
        command: Mapping[str, Any],
        idempotency_key: Optional[str],
    ) -> Dict[str, Any]:
        try:
            return self._data_foundation().mark(
                opportunity_id, command, idempotency_key
            )
        except Exception as exc:
            self._raise_data_foundation_error(exc)

    def opportunity_draft(
        self,
        opportunity_id: str,
        command: Mapping[str, Any],
        idempotency_key: Optional[str],
    ) -> Dict[str, Any]:
        try:
            return self._data_foundation().draft(
                opportunity_id, command, idempotency_key
            )
        except Exception as exc:
            self._raise_data_foundation_error(exc)

    def full_data_backup_create(
        self, command: Mapping[str, Any], idempotency_key: Optional[str]
    ) -> Dict[str, Any]:
        try:
            return self._data_foundation().full_backup_create(
                command, idempotency_key
            )
        except Exception as exc:
            self._raise_data_foundation_error(exc)

    def full_data_backup_verify(
        self, command: Mapping[str, Any]
    ) -> Dict[str, Any]:
        try:
            return self._data_foundation().full_backup_verify(command)
        except Exception as exc:
            self._raise_data_foundation_error(exc)
