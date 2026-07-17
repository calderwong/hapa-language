"""Deterministic JSON command-line adapter for Hapa Language.

The CLI is intentionally a thin adapter over :class:`HapaLanguageService`.
It never reimplements domain transitions, and it emits exactly one JSON value
for every completed command.  Human-readable guidance belongs in ``--help``
and :mod:`docs/CLI.md`; command results and failures remain machine stable.
"""

from __future__ import annotations

import argparse
import json
import math
import re
import sys
import tempfile
import uuid
from pathlib import Path
from typing import Any, Dict, Mapping, Optional, Sequence, TextIO, Tuple

from . import NODE_ID, ORIGIN_NAMESPACE, __version__
from .constants import CONTRACT_VERSION, DEFAULT_HOST, DEFAULT_PORT, asset_root


IDEMPOTENCY_PATTERN = re.compile(r"^[A-Za-z0-9._:-]{1,128}$")


class CliError(RuntimeError):
    """A stable, operator-safe CLI boundary error."""

    def __init__(self, code: str, message: str, status: int = 400) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.status = status

    def as_result(self) -> Dict[str, Any]:
        return {
            "ok": False,
            "error": {
                "code": self.code,
                "message": self.message,
                "status": self.status,
            },
        }


class JsonArgumentParser(argparse.ArgumentParser):
    """Convert parser failures to the same JSON error contract as commands."""

    def error(self, message: str) -> None:
        raise CliError("invalid_arguments", message, 400)


def _payload_arguments(parser: argparse.ArgumentParser) -> None:
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--json", dest="json_payload", help="JSON object payload")
    group.add_argument(
        "--input",
        dest="input_path",
        metavar="PATH",
        help="read a JSON object from PATH, or '-' for stdin",
    )


def _mutation_arguments(parser: argparse.ArgumentParser) -> None:
    _payload_arguments(parser)
    parser.add_argument("--idempotency-key", metavar="KEY")
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="validate intent and report the plan without changing state",
    )


def _parser() -> argparse.ArgumentParser:
    parser = JsonArgumentParser(prog="hapa-language")
    parser.add_argument("--state-root", metavar="PATH", help="override mutable state root")
    parser.add_argument("--data-root", metavar="PATH", help="override committed content root")
    parser.add_argument("--pretty", action="store_true", help="indent JSON output")
    commands = parser.add_subparsers(dest="command")

    commands.add_parser("about", help="show stable application identity")
    commands.add_parser("health", help="show the public constant health result")
    commands.add_parser("status", help="show protected runtime status")
    commands.add_parser("readiness", help="run readiness checks")
    commands.add_parser("capabilities", help="list feature and route truth states")
    commands.add_parser("routes", help="list the operation contract")
    commands.add_parser("cards", help="list candidate Meaning Cards")

    data = commands.add_parser(
        "data", help="inspect and operate the bounded local data foundation"
    )
    data_actions = data.add_subparsers(dest="data_action", required=True)
    data_actions.add_parser("status", help="show corpus, custody, and science truth states")
    data_hybrid = data_actions.add_parser(
        "hybrid", help="inspect the canonical and disposable storage tiers"
    )
    data_hybrid_actions = data_hybrid.add_subparsers(
        dest="data_hybrid_action", required=True
    )
    data_hybrid_actions.add_parser(
        "status", help="show append-only shadow receipts without network or writes"
    )
    data_capacity = data_actions.add_parser(
        "capacity", help="inspect device-scoped capacity reservations"
    )
    data_capacity_actions = data_capacity.add_subparsers(
        dest="data_capacity_action", required=True
    )
    data_capacity_actions.add_parser(
        "status", help="show the redacted append-only reservation ledger"
    )
    data_current = data_actions.add_parser(
        "current", help="inspect the locked WikiDict current-refresh state"
    )
    data_current_actions = data_current.add_subparsers(
        dest="data_current_action", required=True
    )
    data_current_actions.add_parser(
        "status", help="show read-only capacity, acquisition, snapshot, and lineage truth"
    )
    data_source_locks = data_actions.add_parser(
        "source-locks", help="inspect committed independent-evidence source locks"
    )
    data_source_lock_actions = data_source_locks.add_subparsers(
        dest="data_source_lock_action", required=True
    )
    data_source_lock_actions.add_parser(
        "status", help="show pure source, rights, expiry, scope, and toolchain debt"
    )
    current_jobs = data_current_actions.add_parser(
        "jobs", help="list redacted durable current-refresh jobs"
    )
    current_jobs.add_argument("--limit", type=int, default=50)
    current_show = data_current_actions.add_parser(
        "show", help="show one durable current-refresh job"
    )
    current_show.add_argument("job_id")
    for operation in ("plan", "fetch", "build", "verify"):
        current_submit = data_current_actions.add_parser(
            operation, help="queue a durable %s job" % operation
        )
        _mutation_arguments(current_submit)
        current_submit.add_argument("--expected-state", default="absent")
        current_submit.add_argument("--expected-version", type=int, default=0)
        current_submit.add_argument(
            "--network-authority",
            choices=("none", "allow_exact_wikimedia_https"),
            default=None,
        )
    for action in ("cancel", "resume", "recover"):
        current_control = data_current_actions.add_parser(
            action, help="%s a durable current-refresh job" % action
        )
        current_control.add_argument("job_id")
        current_control.add_argument("--expected-state", required=True)
        current_control.add_argument("--expected-version", required=True, type=int)
        current_control.add_argument("--idempotency-key")
        current_control.add_argument("--dry-run", action="store_true")
    current_worker = data_current_actions.add_parser(
        "worker", help="run one leased current-refresh worker phase"
    )
    current_worker.add_argument("--once", action="store_true", required=True)
    data_wiktionary = data_actions.add_parser(
        "wiktionary",
        help="inspect and operate exact-lock core-six Wiktionary byte custody",
    )
    wiktionary_actions = data_wiktionary.add_subparsers(
        dest="data_wiktionary_action", required=True
    )
    wiktionary_actions.add_parser(
        "status", help="show redacted acquisition, truth, rights, and readiness state"
    )
    wiktionary_jobs = wiktionary_actions.add_parser(
        "jobs", help="list redacted durable Wiktionary acquisition jobs"
    )
    wiktionary_jobs.add_argument("--limit", type=int, default=50)
    wiktionary_show = wiktionary_actions.add_parser(
        "show", help="show one durable Wiktionary acquisition job"
    )
    wiktionary_show.add_argument("job_id")
    for operation in ("plan", "acquire", "verify"):
        wiktionary_submit = wiktionary_actions.add_parser(
            operation, help="queue a durable %s job" % operation
        )
        _mutation_arguments(wiktionary_submit)
        wiktionary_submit.add_argument("--expected-state", default="absent")
        wiktionary_submit.add_argument("--expected-version", type=int, default=0)
        wiktionary_submit.add_argument(
            "--network-authority",
            choices=("none", "allow_exact_locked_wikimedia_https"),
            default=None,
        )
    for action in ("cancel", "resume", "recover"):
        wiktionary_control = wiktionary_actions.add_parser(
            action, help="%s a durable Wiktionary acquisition job" % action
        )
        wiktionary_control.add_argument("job_id")
        wiktionary_control.add_argument("--expected-state", required=True)
        wiktionary_control.add_argument("--expected-version", required=True, type=int)
        wiktionary_control.add_argument("--idempotency-key")
        wiktionary_control.add_argument("--dry-run", action="store_true")
    wiktionary_worker = wiktionary_actions.add_parser(
        "worker", help="run one leased Wiktionary acquisition worker phase"
    )
    wiktionary_worker.add_argument("--once", action="store_true", required=True)
    data_actions.add_parser("catalog", help="show validated local source catalog summaries")
    data_jobs = data_actions.add_parser("jobs", help="list redacted managed job summaries")
    data_jobs.add_argument("--limit", type=int, default=50)
    data_search = data_actions.add_parser("search", help="search the local lexicon index")
    data_search.add_argument("query")
    data_search.add_argument("--language", required=True)
    data_search.add_argument("--target-language")
    data_search.add_argument("--match", choices=("exact", "prefix"), default="prefix")
    data_search.add_argument("--limit", type=int, default=25)
    data_search.add_argument("--cursor")
    data_search.add_argument("--offline", action="store_true", default=True)
    full_backup = data_actions.add_parser(
        "full-backup", help="create or verify a service-selected full-data bundle"
    )
    full_backup_actions = full_backup.add_subparsers(
        dest="full_backup_action", required=True
    )
    full_backup_create = full_backup_actions.add_parser("create")
    _mutation_arguments(full_backup_create)
    full_backup_create.add_argument("--backup-id", required=True)
    full_backup_create.add_argument(
        "--storage-intent",
        choices=("auto", "same_device", "independent_storage"),
        default="auto",
    )
    full_backup_create.add_argument(
        "--copy-strategy", choices=("auto", "byte_copy", "apfs_clone"), default="auto"
    )
    full_backup_create.add_argument("--source-offline", action="store_true")
    full_backup_create.add_argument("--offline", action="store_true", default=True)
    full_backup_verify = full_backup_actions.add_parser("verify")
    full_backup_verify.add_argument("--backup-id", required=True)
    full_backup_verify.add_argument("--offline", action="store_true", default=True)

    opportunities = commands.add_parser(
        "opportunities", help="discover, rank, triage, and forge candidate opportunities"
    )
    opportunity_actions = opportunities.add_subparsers(
        dest="opportunity_action", required=True
    )
    opportunity_list = opportunity_actions.add_parser("list")
    opportunity_list.add_argument("--source-language")
    opportunity_list.add_argument("--target-language")
    opportunity_list.add_argument("--truth-status")
    opportunity_list.add_argument("--review-status")
    opportunity_list.add_argument("--triage-status")
    opportunity_list.add_argument("--limit", type=int, default=25)
    opportunity_list.add_argument("--cursor")
    opportunity_list.add_argument("--offline", action="store_true", default=True)
    opportunity_show = opportunity_actions.add_parser("show")
    opportunity_show.add_argument("opportunity_id")
    opportunity_show.add_argument("--offline", action="store_true", default=True)
    opportunity_discover = opportunity_actions.add_parser("discover")
    _mutation_arguments(opportunity_discover)
    opportunity_discover.add_argument("--limit", type=int, default=50)
    opportunity_discover.add_argument("--offline", action="store_true", default=True)
    opportunity_rank = opportunity_actions.add_parser("rank")
    _payload_arguments(opportunity_rank)
    opportunity_rank.add_argument("--limit", type=int, default=100)
    opportunity_rank_mode = opportunity_rank.add_mutually_exclusive_group()
    opportunity_rank_mode.add_argument(
        "--dry-run", dest="dry_run", action="store_true"
    )
    opportunity_rank_mode.add_argument(
        "--store",
        dest="dry_run",
        action="store_false",
        help="store each complete validated score receipt in the local corpus",
    )
    opportunity_rank.set_defaults(dry_run=True)
    opportunity_rank.add_argument("--offline", action="store_true", default=True)
    opportunity_triage = opportunity_actions.add_parser("triage")
    _mutation_arguments(opportunity_triage)
    opportunity_triage.add_argument("opportunity_id")
    opportunity_triage.add_argument("--expected-version", type=int)
    opportunity_triage.add_argument("--occurred-at")
    opportunity_triage.add_argument("--actor-id")
    opportunity_triage.add_argument(
        "--action",
        choices=(
            "needs_evidence",
            "shortlist",
            "defer",
            "reject",
            "route_data_repair",
            "mark_card_candidate",
            "supersede",
        ),
    )
    opportunity_triage.add_argument("--reason-code")
    opportunity_triage.add_argument("--evidence-id", action="append", dest="evidence_ids")
    opportunity_triage.add_argument("--offline", action="store_true", default=True)
    for name in ("mark", "draft"):
        forge_action = opportunity_actions.add_parser(name)
        _mutation_arguments(forge_action)
        forge_action.add_argument("opportunity_id")
        forge_action.add_argument("--value-score", help="exact value-score JSON object")
        forge_action.add_argument("--triage-action", help="exact triage-action JSON object")
        forge_action.add_argument("--content", help="candidate content JSON object")
        if name == "mark":
            forge_action.add_argument("--actor-id")
            forge_action.add_argument("--expected-version", type=int)
            forge_action.add_argument("--reason-code")
            forge_action.add_argument(
                "--evidence-id", action="append", dest="evidence_ids"
            )
        else:
            forge_action.add_argument("--marker-receipt-id")
            forge_action.add_argument(
                "--content-inputs", help="compact candidate-content refinements JSON object"
            )
        forge_action.add_argument("--offline", action="store_true", default=True)

    card_plane = commands.add_parser(
        "card-plane", help="stage offline Universal Card events and import receipts"
    )
    card_plane_actions = card_plane.add_subparsers(
        dest="card_plane_action", required=True
    )
    card_plane_actions.add_parser(
        "status", help="show local Card-plane delivery truth"
    )
    card_plane_actions.add_parser(
        "delivery-eligibility",
        help="check the reviewer-approval gate without loading credentials or sending",
    )
    card_plane_export = card_plane_actions.add_parser(
        "export", help="build a deterministic offline handoff package"
    )
    card_plane_export.add_argument(
        "--output", metavar="PATH", help="atomically write only the package to PATH"
    )
    card_plane_stage = card_plane_actions.add_parser(
        "stage", help="persist immutable events in the dedicated local outbox"
    )
    _mutation_arguments(card_plane_stage)
    card_plane_ack = card_plane_actions.add_parser(
        "acknowledge", help="import one strict operator-attested receipt object"
    )
    _mutation_arguments(card_plane_ack)

    card = commands.add_parser("card", help="read one complete Card bundle")
    card.add_argument("identifier")
    graph = commands.add_parser("graph", help="read one Card's meaning graph")
    graph.add_argument("identifier")
    commands.add_parser("sources", help="list evidence sources")

    profile = commands.add_parser("profile", help="read or initialize the private local learner profile")
    profile.add_argument("--learner-id", default="learner:local")
    profile_actions = profile.add_subparsers(dest="profile_action")
    onboard = profile_actions.add_parser("onboard", help="store privacy-first onboarding choices")
    _mutation_arguments(onboard)
    onboard.add_argument("--learner-id")
    onboard.add_argument("--known-language", action="append", dest="known_languages")
    onboard.add_argument("--goal", action="append", dest="goals")
    onboard.add_argument("--privacy-acknowledged", action="store_true", default=None)
    onboard.add_argument(
        "--voice-preference", choices=("not_now", "ask_if_available")
    )
    onboard.add_argument(
        "--sync-preference", choices=("local_only", "ask_if_available")
    )
    consent = profile_actions.add_parser("consent", help="revoke or request scoped capability consent")
    _mutation_arguments(consent)
    consent.add_argument("--learner-id")
    consent.add_argument("--purpose", choices=("voice_capture", "peer_sync"))
    consent_choice = consent.add_mutually_exclusive_group()
    consent_choice.add_argument("--allow", action="store_const", const=True, dest="allowed")
    consent_choice.add_argument("--revoke", action="store_const", const=False, dest="allowed")
    consent.set_defaults(allowed=None)
    progress = commands.add_parser("progress", help="read private local progress")
    progress.add_argument("--learner-id", default="learner:local")

    lesson = commands.add_parser("lesson", help="run lesson transitions")
    lesson_actions = lesson.add_subparsers(dest="lesson_action", required=True)
    lesson_show = lesson_actions.add_parser("show", help="read a saved lesson and resume cursor")
    lesson_show.add_argument("--lesson-id", required=True)
    lesson_start = lesson_actions.add_parser("start")
    _mutation_arguments(lesson_start)
    lesson_start.add_argument("--card-id")
    lesson_start.add_argument("--learner-id")
    lesson_start.add_argument("--lesson-id")
    lesson_step = lesson_actions.add_parser("step")
    _mutation_arguments(lesson_step)
    lesson_step.add_argument("--lesson-id")
    lesson_step.add_argument("--step")
    lesson_step.add_argument("--observation", help="bounded JSON evidence object")
    lesson_step.add_argument("--expected-version", type=int)
    lesson_complete = lesson_actions.add_parser("complete")
    _mutation_arguments(lesson_complete)
    lesson_complete.add_argument("--lesson-id")
    lesson_complete.add_argument("--expected-version", type=int)

    practice = commands.add_parser("practice", help="record private practice evidence")
    _mutation_arguments(practice)
    practice.add_argument("--action", choices=("record", "reverse_credit"))
    practice.add_argument("--card-id")
    practice.add_argument("--learner-id")
    practice.add_argument("--lesson-id")
    practice.add_argument("--stage")
    practice.add_argument("--mastery", help="JSON object of mastery dimensions")
    practice.add_argument("--attempt", help="bounded JSON attempt object")
    practice.add_argument("--feedback", help="bounded JSON coded feedback object")
    practice.add_argument("--expected-lesson-version", type=int)
    practice.add_argument("--reversal-of")
    practice.add_argument("--reason-code")
    practice.add_argument("--expected-credit-version", type=int)

    learning = commands.add_parser(
        "learning-intelligence",
        help="manage consented lesson-effectiveness evidence and reviewed adaptations",
    )
    learning_actions = learning.add_subparsers(
        dest="learning_action", required=True
    )
    learning_actions.add_parser("status", help="show safe aggregate and revision status")
    for name in ("consent", "derive", "withdraw", "propose", "review"):
        action = learning_actions.add_parser(name)
        _mutation_arguments(action)
    learning_select = learning_actions.add_parser(
        "select", help="select a baseline or reviewed later-learner lesson version"
    )
    _payload_arguments(learning_select)

    recommendation = commands.add_parser(
        "recommendation", help="inspect policy or preview Today quests"
    )
    recommendation_actions = recommendation.add_subparsers(
        dest="recommendation_action", required=True
    )
    recommendation_actions.add_parser(
        "policy", help="show the deterministic recommendation policy"
    )
    recommendation_preview = recommendation_actions.add_parser(
        "preview", help="compute a non-storing recommendation preview"
    )
    _payload_arguments(recommendation_preview)
    recommendation_preview.add_argument("--learner-id")
    recommendation_preview.add_argument("--as-of")
    recommendation_preview.add_argument("--limit", type=int)
    recommendation_preview.add_argument(
        "--weight", action="append", dest="recommendation_weights", metavar="FACTOR=VALUE"
    )
    recommendation_preview.add_argument("--dry-run", action="store_true", default=None)

    trajectory = commands.add_parser(
        "trajectory", help="project or revise private transfer trajectories"
    )
    trajectory_actions = trajectory.add_subparsers(
        dest="trajectory_action", required=True
    )
    trajectory_project = trajectory_actions.add_parser(
        "project", help="project accountable practice and hypothesis lineage"
    )
    _payload_arguments(trajectory_project)
    trajectory_project.add_argument("--card-id")
    trajectory_project.add_argument("--learner-id")
    trajectory_project.add_argument("--target-language")
    trajectory_project.add_argument(
        "--known-language", action="append", dest="known_languages"
    )
    trajectory_propose = trajectory_actions.add_parser(
        "propose", help="propose a private transfer hypothesis"
    )
    _mutation_arguments(trajectory_propose)
    trajectory_propose.add_argument("--card-id")
    trajectory_propose.add_argument("--learner-id")
    trajectory_propose.add_argument("--target-language")
    trajectory_propose.add_argument(
        "--known-language", action="append", dest="known_languages"
    )
    trajectory_revise = trajectory_actions.add_parser(
        "revise", help="revise the current head of a hypothesis chain"
    )
    _mutation_arguments(trajectory_revise)
    trajectory_revise.add_argument("--revision-of")
    trajectory_revise.add_argument("--expected-version", type=int)
    trajectory_revise.add_argument(
        "--status", choices=("revised", "rejected", "withdrawn")
    )
    trajectory_revise.add_argument(
        "--learner-position",
        choices=("unreviewed", "confirmed", "disputed", "rejected"),
    )
    trajectory_revise.add_argument("--confidence", type=float)
    trajectory_revise.add_argument(
        "--known-language", action="append", dest="known_languages"
    )

    reviews = commands.add_parser("reviews", help="list the delayed review queue")
    reviews.add_argument("--learner-id", default="learner:local")

    contributions = commands.add_parser("contributions", help="list or review proposals")
    contribution_actions = contributions.add_subparsers(dest="contribution_action")
    propose = contribution_actions.add_parser("propose")
    _mutation_arguments(propose)
    propose.add_argument("--card-id")
    propose.add_argument("--author-id")
    propose.add_argument("--proposal", help="JSON object containing proposed knowledge")
    propose.add_argument("--contribution-id")
    review = contribution_actions.add_parser("review")
    _mutation_arguments(review)
    review.add_argument("--contribution-id")
    review.add_argument("--reviewer-id")
    review.add_argument("--decision", choices=("accept", "revise", "reject"))
    review.add_argument("--note")
    review.add_argument("--expected-version", type=int)

    governance = commands.add_parser(
        "governance", help="review exact Claim or contribution versions"
    )
    governance_actions = governance.add_subparsers(
        dest="governance_action", required=True
    )
    governance_actions.add_parser("cases", help="list local-private review cases")
    governance_open = governance_actions.add_parser(
        "open", help="open the deterministic case for one exact target version"
    )
    _mutation_arguments(governance_open)
    governance_open.add_argument("--target-kind", choices=("claim", "contribution"))
    governance_open.add_argument("--target-id")
    governance_open.add_argument("--target-version")
    governance_open.add_argument("--opened-by")
    governance_act = governance_actions.add_parser(
        "act", help="append one of the seven scoped review actions"
    )
    _mutation_arguments(governance_act)
    governance_act.add_argument("--review-case-id")
    governance_act.add_argument("--expected-version", type=int)
    governance_act.add_argument(
        "--review-action", help="complete review-action command as a JSON object"
    )
    governance_view = governance_actions.add_parser(
        "view", help="project a local curated Claim view without storing it"
    )
    _payload_arguments(governance_view)
    governance_view.add_argument("--card-id")
    governance_view.add_argument("--scope", help="full eight-field scope JSON")
    governance_view.add_argument("--curator", help="declared curator actor JSON")

    lineage = commands.add_parser(
        "lineage", help="inspect and act on exact artifact lineage conflicts"
    )
    lineage_actions = lineage.add_subparsers(
        dest="lineage_action", required=True
    )
    lineage_actions.add_parser("conflicts", help="list the shared conflict workbench")
    lineage_conflict = lineage_actions.add_parser(
        "conflict", help="show lineage detail for one exact artifact identity"
    )
    lineage_conflict.add_argument("artifact_id")
    lineage_actions.add_parser("actions", help="list local lineage action records")
    lineage_act = lineage_actions.add_parser(
        "act", help="append one exact local-private lineage action"
    )
    _mutation_arguments(lineage_act)
    lineage_act.add_argument(
        "--action",
        dest="lineage_kind",
        choices=("fork", "cite", "compatible_merge", "supersede", "retract"),
    )
    lineage_act.add_argument("--actor-id")
    lineage_act.add_argument("--card-id")
    lineage_act.add_argument("--card-version")
    lineage_act.add_argument("--inputs", help="JSON array of exact ArtifactRefs")
    lineage_act.add_argument("--result", help="JSON exact result ArtifactRef or null")
    lineage_act.add_argument("--scope", help="JSON exact lineage scope")
    lineage_act.add_argument("--evidence-refs", help="JSON array of exact evidence ArtifactRefs")
    lineage_act.add_argument("--governance-ref", help="JSON exact governance ArtifactRef")
    lineage_act.add_argument("--presentation", help="JSON typed presentation operations")
    lineage_act.add_argument("--expected-projection-digest")
    lineage_publish = lineage_actions.add_parser(
        "publish", help="queue or push one receipt-only lineage event"
    )
    _mutation_arguments(lineage_publish)
    lineage_publish.add_argument("--action-id")
    lineage_publish.add_argument("--expected-version", type=int)
    lineage_publish.add_argument("--mode", choices=("queue", "push"))
    lineage_publish.add_argument("--audience")
    lineage_publish.add_argument("--license", dest="license_id")
    lineage_publish.add_argument("--identity-mode")
    lineage_trust = lineage_actions.add_parser(
        "trust", help="list or update exact signing-key trust"
    )
    _mutation_arguments(lineage_trust)
    lineage_trust.add_argument("--key-id")
    lineage_trust.add_argument(
        "--state", dest="trust_state", choices=("trusted", "blocked")
    )
    lineage_trust.add_argument("--reason-code")
    lineage_trust.add_argument("--expected-version", type=int)

    events = commands.add_parser("events", help="verify event history")
    event_actions = events.add_subparsers(dest="events_action", required=True)
    event_actions.add_parser("verify")

    export = commands.add_parser("export", help="export a validated JSON-LD projection")
    export.add_argument("--card", action="append", dest="cards", metavar="ID")
    export.add_argument("--output", metavar="PATH", help="atomically write the bundle to PATH")

    import_command = commands.add_parser("import", help="verify a JSON-LD bundle without import")
    _payload_arguments(import_command)
    import_command.add_argument("--dry-run", action="store_true", required=True)

    sync = commands.add_parser("sync", help="inspect or request selective peer sync")
    sync_actions = sync.add_subparsers(dest="sync_action", required=True)
    sync_actions.add_parser("status")
    sync_actions.add_parser("doctor")
    for name in ("init", "select", "append", "push", "pull"):
        action = sync_actions.add_parser(name)
        _mutation_arguments(action)
    for name in ("catalog", "verify", "inspect"):
        action = sync_actions.add_parser(name)
        _payload_arguments(action)
    recovery = sync_actions.add_parser(
        "recovery", help="inspect and annotate retained peer snapshots"
    )
    recovery_actions = recovery.add_subparsers(
        dest="recovery_action", required=True
    )
    recovery_actions.add_parser("status", help="show truthful recovery capability and counts")
    recovery_actions.add_parser("list", help="list retained snapshot projections")
    recovery_show = recovery_actions.add_parser("show", help="show one exact retained snapshot")
    recovery_show.add_argument("snapshot_digest")
    for name in ("verify", "materialize", "retry", "rebase", "discard"):
        action = recovery_actions.add_parser(name)
        _mutation_arguments(action)
        action.add_argument("--replica-id")
        action.add_argument("--expected-replica-version", type=int)
        if name in {"verify", "materialize", "rebase", "discard"}:
            action.add_argument("--snapshot-digest")
        if name == "rebase":
            action.add_argument("--target-snapshot-digest")
        if name == "retry":
            action.add_argument("--prior-operation-id")

    backup = commands.add_parser("backup", help="create or verify recovery bundles")
    backup_actions = backup.add_subparsers(dest="backup_action", required=True)
    backup_actions.add_parser("status")
    backup_create = backup_actions.add_parser("create")
    backup_create.add_argument("--destination", metavar="PATH")
    backup_create.add_argument("--idempotency-key", metavar="KEY")
    backup_create.add_argument(
        "--acknowledge-private-plaintext",
        action="store_true",
        help="confirm that this owner-selected backup contains private plaintext data",
    )
    backup_create.add_argument("--dry-run", action="store_true")
    backup_verify = backup_actions.add_parser("verify")
    backup_verify.add_argument("path")
    backup_restore = backup_actions.add_parser("restore")
    backup_restore.add_argument("path")
    backup_restore.add_argument(
        "--dry-run",
        action="store_true",
        required=True,
        help="verify restore eligibility without replacing live databases",
    )

    commands.add_parser("doctor", help="run local dependency and custody diagnostics")
    commands.add_parser("smoke", help="run the canonical isolated smoke flow")
    commands.add_parser("init", help="initialize and verify local state")

    launch = commands.add_parser(
        "launch", help="start or reuse the managed local UI/API in the background"
    )
    launch.add_argument("--host", default=DEFAULT_HOST)
    launch.add_argument("--port", type=int, default=DEFAULT_PORT)
    launch.add_argument(
        "--open", action="store_true", dest="open_browser", help="open the clean local URL"
    )

    server = commands.add_parser("server", help="inspect or stop the managed local server")
    server_actions = server.add_subparsers(dest="server_action", required=True)
    server_actions.add_parser("status", help="authenticate and inspect the managed process")
    server_actions.add_parser("bootstrap", help="inspect automatic same-origin browser-session readiness")
    server_actions.add_parser("stop", help="authenticate and gracefully stop the managed process")
    server_actions.add_parser("repair", help="remove only a locked, proven-stale runtime receipt")

    for name in ("serve", "bootstrap"):
        serve = commands.add_parser(
            name,
            help=(
                "serve the UI/API with automatic same-origin browser sessions"
                if name == "serve"
                else "launch the UI/API with automatic same-origin browser sessions"
            ),
        )
        serve.add_argument("--host", default=DEFAULT_HOST)
        serve.add_argument("--port", type=int, default=DEFAULT_PORT)

    return parser


def _reject_pairs(pairs: Sequence[Tuple[str, Any]]) -> Dict[str, Any]:
    value: Dict[str, Any] = {}
    for key, item in pairs:
        if key in value:
            raise ValueError("duplicate JSON object key")
        value[key] = item
    return value


def _reject_nonfinite(_value: str) -> None:
    raise ValueError("non-finite JSON number")


def _json_object(raw: str, *, source: str) -> Dict[str, Any]:
    try:
        value = json.loads(
            raw,
            object_pairs_hook=_reject_pairs,
            parse_constant=_reject_nonfinite,
        )
    except (UnicodeError, ValueError, json.JSONDecodeError) as exc:
        raise CliError("invalid_json", "%s is not valid JSON" % source, 400) from exc
    if not isinstance(value, dict):
        raise CliError("invalid_json", "%s must contain a JSON object" % source, 400)
    return value


def _payload(args: argparse.Namespace, stdin: TextIO) -> Dict[str, Any]:
    raw = getattr(args, "json_payload", None)
    path = getattr(args, "input_path", None)
    if raw is not None:
        return _json_object(raw, source="--json")
    if path is None:
        return {}
    if path == "-":
        return _json_object(stdin.read(), source="stdin")
    selected = Path(path).expanduser()
    try:
        return _json_object(selected.read_text(encoding="utf-8"), source="--input")
    except (OSError, UnicodeError) as exc:
        raise CliError("input_unavailable", "JSON input could not be read", 400) from exc


def _json_field(raw: Optional[str], name: str) -> Optional[Dict[str, Any]]:
    return None if raw is None else _json_object(raw, source=name)


def _recommendation_weight_map(values: Optional[Sequence[str]]) -> Optional[Dict[str, Any]]:
    if values is None:
        return None
    result: Dict[str, Any] = {}
    for raw in values:
        name, separator, encoded = raw.partition("=")
        if not separator or not name or not encoded or name in result:
            raise CliError(
                "invalid_weights",
                "--weight must use one unique FACTOR=VALUE pair",
                400,
            )
        try:
            number = json.loads(encoded, parse_constant=_reject_nonfinite)
        except (ValueError, json.JSONDecodeError) as exc:
            raise CliError("invalid_weights", "--weight value is not valid JSON", 400) from exc
        if isinstance(number, bool) or not isinstance(number, (int, float)):
            raise CliError("invalid_weights", "--weight value must be numeric", 400)
        result[name] = number
    return result


def _merge_payload(base: Mapping[str, Any], **values: Any) -> Dict[str, Any]:
    result = dict(base)
    for key, value in values.items():
        if value is not None:
            result[key] = value
    return result


def _validate_idempotency_key(value: Any, *, required: bool) -> Optional[str]:
    if value is None and not required:
        return None
    if not isinstance(value, str) or not value:
        raise CliError(
            "idempotency_key_required",
            "--idempotency-key is required for stored mutations",
            400,
        )
    if not IDEMPOTENCY_PATTERN.fullmatch(value):
        raise CliError(
            "invalid_idempotency_key",
            "idempotency key must use 1-128 letters, numbers, '.', '_', ':', or '-'",
            400,
        )
    return value


def _idempotency_key(args: argparse.Namespace) -> str:
    value = _validate_idempotency_key(
        getattr(args, "idempotency_key", None), required=True
    )
    assert value is not None
    return value


def _service(args: argparse.Namespace) -> Any:
    from .service import HapaLanguageService

    return HapaLanguageService(data_root=args.data_root, state_root=args.state_root)


_MUTATION_METHODS = {
    "profile.onboard": "profile_onboard",
    "profile.consent": "profile_consent",
    "lesson.start": "lesson_start",
    "lesson.step": "lesson_step",
    "lesson.complete": "lesson_complete",
    "practice.record": "practice",
    "contribution.propose": "contribution_propose",
    "contribution.review": "contribution_review",
    "governance.open": "governance_review_case_open",
    "governance.action": "governance_review_action_append",
    "lineage.action": "lineage_action_create",
    "lineage.publish": "lineage_publish",
    "lineage.trust": "lineage_trust_set",
}

_MUTATION_RESULTS = {
    "profile.onboard": ("profile", "learner_profile"),
    "profile.consent": ("consent", "profile_consent"),
    "lesson.start": ("lesson", "lesson"),
    "lesson.step": ("lesson", "lesson"),
    "lesson.complete": ("lesson", "lesson"),
    "practice.record": ("practice", "practice"),
    "contribution.propose": ("contribution", "contribution"),
    "contribution.review": ("contribution", "contribution"),
    "governance.open": ("review_case", "review_case"),
    "governance.action": ("review_case", "review_case"),
    "lineage.action": ("record", "artifact_lineage_action"),
    "lineage.publish": ("record", "artifact_lineage_publication"),
    "lineage.trust": ("trust", "artifact_lineage_trust"),
}

_PLAN_FIELDS = {
    "profile.onboard": ("onboarding_complete", "status", "custody", "export_class"),
    "profile.consent": ("purpose", "allowed", "status", "capability"),
    "lesson.start": ("candidate_code", "status", "step_index", "current_stage_id", "evidence_status", "truth_state"),
    "lesson.step": ("candidate_code", "status", "step_index", "current_stage_id", "evidence_status", "truth_state"),
    "lesson.complete": ("candidate_code", "status", "step_index", "completion_quality", "evidence_status", "truth_state"),
    "practice.record": (
        "record_type", "candidate_code", "privacy_class", "export_class",
        "credit_status", "credit_delta",
    ),
    "contribution.propose": ("candidate_code", "status", "accepted_for_teaching"),
    "contribution.review": ("candidate_code", "status", "accepted_for_teaching"),
    "governance.open": ("privacy_class", "export_class"),
    "governance.action": ("privacy_class", "export_class"),
    "lineage.action": ("action_id", "custody_state"),
    "lineage.publish": ("action_id", "custody_state"),
    "lineage.trust": ("key_id", "state", "reason_code"),
}


def _event_counts(service: Any) -> Dict[str, int]:
    return {
        partition: len(service.storage.events(partition))
        for partition in ("private", "public")
    }


def _clone_service(service: Any, destination: str) -> Any:
    """Create a transactionally consistent throwaway ledger clone."""

    from .service import HapaLanguageService
    from .storage import Storage

    clone_storage = Storage(destination)
    for partition in ("private", "public"):
        source = service.storage.connect(partition)
        target = clone_storage.connect(partition)
        try:
            source.backup(target)
            target.commit()
        finally:
            target.close()
            source.close()
    return HapaLanguageService(
        data_root=service.data_root,
        storage=clone_storage,
        identity_signer=service._identity_signer,
        sync_runtime=None,
    )


def _redacted_plan(
    operation: str,
    result: Mapping[str, Any],
    *,
    event_delta: Mapping[str, int],
) -> Dict[str, Any]:
    state_key, target_type = _MUTATION_RESULTS[operation]
    state = result.get(state_key)
    safe_state = state if isinstance(state, Mapping) else {}
    plan: Dict[str, Any] = {
        "target_type": target_type,
        "would_append_events": dict(event_delta),
        "idempotent_replay": bool(
            isinstance(result.get("receipt"), Mapping)
            and result["receipt"].get("idempotent") is True
        ),
    }
    version = safe_state.get("version")
    if isinstance(version, int) and not isinstance(version, bool):
        plan["next_version"] = version
    for field in _PLAN_FIELDS[operation]:
        value = safe_state.get(field)
        if isinstance(value, (str, int, bool)) and not isinstance(value, float):
            plan[field] = value
        elif field == "credit_delta" and isinstance(value, float) and math.isfinite(value):
            plan[field] = value
    return plan


def _dry_run_mutation(
    service: Any,
    args: argparse.Namespace,
    operation: str,
    command: Mapping[str, Any],
) -> Dict[str, Any]:
    """Execute the exact service transition against an isolated SQLite clone."""

    supplied_key = _validate_idempotency_key(
        getattr(args, "idempotency_key", None), required=False
    )
    key = supplied_key or ("cli.dry-run." + uuid.uuid4().hex)
    original_before = _event_counts(service)
    with tempfile.TemporaryDirectory(prefix="hapa-language-cli-plan-") as temporary:
        clone = _clone_service(service, temporary)
        clone_before = _event_counts(clone)
        method = getattr(clone, _MUTATION_METHODS[operation])
        result = method(command, key)
        clone_after = _event_counts(clone)
    original_after = _event_counts(service)
    if original_after != original_before:
        raise CliError(
            "dry_run_isolation_failed",
            "dry-run could not prove that live history was unchanged",
            500,
        )
    delta = {
        partition: clone_after[partition] - clone_before[partition]
        for partition in clone_before
    }
    return {
        "ok": True,
        "dry_run": True,
        "status": "validated_not_applied",
        "operation": operation,
        "truth_state": "live_history_unchanged",
        "plan": _redacted_plan(operation, result, event_delta=delta),
    }


def _mutation(service: Any, args: argparse.Namespace, operation: str, command: Mapping[str, Any]) -> Dict[str, Any]:
    if args.dry_run:
        return _dry_run_mutation(service, args, operation, command)
    key = _idempotency_key(args)
    return getattr(service, _MUTATION_METHODS[operation])(command, key)


def _atomic_json(path: str, value: Mapping[str, Any]) -> Dict[str, Any]:
    destination = Path(path).expanduser().absolute()
    temporary = destination.with_name(".%s.tmp" % destination.name)
    if destination.exists() or destination.is_symlink():
        raise CliError("output_exists", "export output already exists", 409)
    try:
        destination.parent.mkdir(parents=True, exist_ok=True)
        encoded = json.dumps(
            value,
            ensure_ascii=False,
            allow_nan=False,
            separators=(",", ":"),
            sort_keys=True,
        ) + "\n"
        with temporary.open("x", encoding="utf-8") as handle:
            handle.write(encoded)
        temporary.replace(destination)
    except OSError as exc:
        try:
            temporary.unlink()
        except OSError:
            pass
        raise CliError("output_unavailable", "export output could not be written", 500) from exc
    return {
        "ok": True,
        "status": "exported_projection_written",
        "path": str(destination),
        "byte_length": len(encoded.encode("utf-8")),
        "truth_state": "candidate_not_accepted_for_teaching",
    }


def _sync_status(service: Any) -> Dict[str, Any]:
    """Prefer a service-integrated adapter; otherwise report its exact fallback."""

    return service.sync_status()


def _unavailable(capability: str, action: str, reason: str) -> Dict[str, Any]:
    return {
        "ok": False,
        "available": False,
        "status": "unavailable",
        "action": action,
        "error": {
            "code": "capability_unavailable",
            "message": "%s is unavailable: %s" % (capability, reason),
            "status": 503,
        },
    }


def _doctor(service: Any) -> Dict[str, Any]:
    checks: Dict[str, Any] = {}
    readiness = service.readiness()
    checks["application"] = {
        "ok": readiness.get("ok") is True,
        "status": readiness.get("status"),
    }
    event_check = service.verify_events()
    checks["event_ledgers"] = {
        "ok": event_check.get("ok") is True,
        "status": event_check.get("status"),
    }
    sync = _sync_status(service)
    sync_doctor = service.sync_doctor()
    checks["peer_sync"] = {
        "ok": sync.get("available") is True,
        "status": sync.get("status", "unavailable"),
        "required_for_local_use": False,
        "doctor": sync_doctor,
    }
    backup = service.backup_status()
    checks["backup"] = {
        "ok": backup.get("available") is True,
        "status": backup.get("status"),
    }
    local_required = checks["application"]["ok"] and checks["event_ledgers"]["ok"] and checks["backup"]["ok"]
    return {
        "ok": local_required,
        "status": "ready" if local_required else "degraded",
        "checks": checks,
        "truth_state": "peer_sync_optional_for_local_operation",
    }


def _serve(args: argparse.Namespace, stdout: TextIO) -> Dict[str, Any]:
    from .api import create_server

    server = create_server(
        args.host,
        args.port,
        state_root=args.state_root,
        data_root=args.data_root,
    )
    result = {
        "ok": True,
        "status": "serving",
        "host": server.bind_host,
        "port": server.bind_port,
        "url": "http://%s:%d/" % (server.bind_host, server.bind_port),
        "browser_session_bootstrap": "automatic_same_origin",
        "manual_bootstrap_required": False,
    }
    _write(result, stdout, pretty=args.pretty)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    # The startup result has already been emitted before the blocking loop.
    return {}


def _dispatch(args: argparse.Namespace, stdin: TextIO, stdout: TextIO) -> Dict[str, Any]:
    command = args.command or "about"
    if command == "about":
        return {
            "ok": True,
            "node_id": NODE_ID,
            "origin_namespace": ORIGIN_NAMESPACE,
            "contract_version": CONTRACT_VERSION,
            "version": __version__,
            "status": "prototype",
        }
    if command == "health":
        from .service import HapaLanguageService

        return HapaLanguageService.health()
    if command in {"serve", "bootstrap"}:
        return _serve(args, stdout)
    if command == "launch":
        from .lifecycle import launch

        return launch(
            state_root=args.state_root,
            data_root=args.data_root,
            host=args.host,
            port=args.port,
            open_browser=args.open_browser,
        )
    if command == "server":
        from . import lifecycle

        action = getattr(lifecycle, args.server_action)
        return action(args.state_root)
    if (
        command == "data"
        and args.data_action == "current"
        and args.data_current_action == "status"
    ):
        from .constants import state_root as default_state_root
        from .current_refresh_projection import (
            CurrentRefreshProjectionError,
            project_current_refresh,
        )

        try:
            return project_current_refresh(args.state_root or default_state_root())
        except CurrentRefreshProjectionError as exc:
            raise CliError(
                exc.code,
                "current-refresh projection could not be verified",
                503,
            ) from exc

    if command == "data" and args.data_action == "source-locks":
        from .source_locks import SourceLockError, source_lock_status

        try:
            data_root = Path(args.data_root).expanduser() if args.data_root else asset_root("data")
            return source_lock_status(data_root=data_root)
        except SourceLockError as exc:
            raise CliError(exc.code, "source-lock status could not be verified", 503) from exc

    if command == "data" and args.data_action == "hybrid":
        from .constants import state_root as default_state_root
        from .elasticsearch_runtime import (
            ElasticsearchRuntimeError,
            project_hybrid_runtime_status,
        )

        try:
            return project_hybrid_runtime_status(args.state_root or default_state_root())
        except ElasticsearchRuntimeError as exc:
            raise CliError(
                exc.code,
                "hybrid projection status could not be verified",
                503,
            ) from exc

    if command == "data" and args.data_action == "capacity":
        from .constants import state_root as default_state_root
        from .capacity_reservations import (
            CapacityReservationCoordinator,
            CapacityReservationError,
            capacity_control_root,
        )

        selected = args.state_root or default_state_root()
        try:
            return CapacityReservationCoordinator(
                capacity_control_root()
            ).status(selected)
        except CapacityReservationError as exc:
            raise CliError(
                exc.code,
                "capacity reservation status could not be verified",
                503,
            ) from exc

    service = _service(args)
    if command == "status":
        return service.status()
    if command == "readiness":
        return service.readiness()
    if command == "capabilities":
        return service.capabilities()
    if command == "routes":
        return service.routes()
    if command == "cards":
        return service.cards()
    if command == "data":
        if args.data_action == "current":
            action = args.data_current_action
            if action == "jobs":
                return service.current_refresh_jobs(limit=args.limit)
            if action == "show":
                return service.current_refresh_job(args.job_id)
            if action == "worker":
                return service.current_refresh_worker_once()
            if action in {"cancel", "resume", "recover"}:
                key = _validate_idempotency_key(
                    getattr(args, "idempotency_key", None),
                    required=not bool(args.dry_run),
                )
                return service.current_refresh_job_action(
                    args.job_id,
                    {
                        "action": action,
                        "expected_state": args.expected_state,
                        "expected_version": args.expected_version,
                        "dry_run": bool(args.dry_run),
                    },
                    key,
                    start_worker=False,
                )
            payload = _merge_payload(
                _payload(args, stdin),
                operation=action,
                expected_state=args.expected_state,
                expected_version=args.expected_version,
                network_authority=args.network_authority,
                dry_run=True if args.dry_run else None,
            )
            dry_run = payload.get("dry_run") is True
            key = _validate_idempotency_key(
                getattr(args, "idempotency_key", None),
                required=not dry_run,
            )
            return service.current_refresh_job_submit(
                payload, key, start_worker=False
            )
        if args.data_action == "wiktionary":
            action = args.data_wiktionary_action
            if action == "status":
                return service.data_foundation_wiktionary_acquisition()
            if action == "jobs":
                return service.wiktionary_acquisition_jobs(limit=args.limit)
            if action == "show":
                return service.wiktionary_acquisition_job(args.job_id)
            if action == "worker":
                return service.wiktionary_acquisition_worker_once()
            if action in {"cancel", "resume", "recover"}:
                key = _validate_idempotency_key(
                    getattr(args, "idempotency_key", None),
                    required=not bool(args.dry_run),
                )
                return service.wiktionary_acquisition_job_action(
                    args.job_id,
                    {
                        "action": action,
                        "expected_state": args.expected_state,
                        "expected_version": args.expected_version,
                        "dry_run": bool(args.dry_run),
                    },
                    key,
                    start_worker=False,
                )
            payload = _merge_payload(
                _payload(args, stdin),
                operation=action,
                expected_state=args.expected_state,
                expected_version=args.expected_version,
                network_authority=args.network_authority,
                dry_run=True if args.dry_run else None,
            )
            dry_run = payload.get("dry_run") is True
            key = _validate_idempotency_key(
                getattr(args, "idempotency_key", None),
                required=not dry_run,
            )
            return service.wiktionary_acquisition_job_submit(
                payload, key, start_worker=False
            )
        if args.data_action == "status":
            return service.data_foundation_status()
        if args.data_action == "catalog":
            return service.data_foundation_catalog()
        if args.data_action == "jobs":
            return service.data_foundation_jobs(limit=args.limit)
        if args.data_action == "search":
            return service.lexicon_search(
                query=args.query,
                language=args.language,
                target_language=args.target_language,
                match=args.match,
                limit=args.limit,
                cursor=args.cursor,
            )
        if args.full_backup_action == "verify":
            return service.full_data_backup_verify(
                {"backup_id": args.backup_id, "offline": bool(args.offline)}
            )
        value = _merge_payload(
            _payload(args, stdin),
            backup_id=args.backup_id,
            storage_intent=args.storage_intent,
            copy_strategy=args.copy_strategy,
            source_offline=bool(args.source_offline),
            dry_run=bool(args.dry_run),
            offline=bool(args.offline),
        )
        key = _validate_idempotency_key(
            args.idempotency_key, required=not args.dry_run
        )
        return service.full_data_backup_create(value, key)
    if command == "opportunities":
        if args.opportunity_action == "list":
            return service.opportunities(
                source_language=args.source_language,
                target_language=args.target_language,
                truth_status=args.truth_status,
                review_status=args.review_status,
                triage_status=args.triage_status,
                limit=args.limit,
                cursor=args.cursor,
            )
        if args.opportunity_action == "show":
            return service.opportunity(args.opportunity_id)
        if args.opportunity_action == "discover":
            value = _merge_payload(
                _payload(args, stdin),
                max_source_senses_per_language=args.limit,
                dry_run=bool(args.dry_run),
                offline=bool(args.offline),
            )
            key = _validate_idempotency_key(
                args.idempotency_key, required=not args.dry_run
            )
            return service.opportunity_discover(value, key)
        if args.opportunity_action == "rank":
            value = _merge_payload(
                _payload(args, stdin),
                limit=args.limit,
                dry_run=bool(args.dry_run),
                offline=bool(args.offline),
            )
            return service.opportunity_rank(value)
        if args.opportunity_action == "triage":
            value = _merge_payload(
                _payload(args, stdin),
                expected_version=args.expected_version,
                occurred_at=args.occurred_at,
                actor_id=args.actor_id,
                action=args.action,
                reason_code=args.reason_code,
                evidence_ids=args.evidence_ids,
                dry_run=bool(args.dry_run),
            )
            key = _validate_idempotency_key(
                args.idempotency_key, required=not args.dry_run
            ) or "cli.opportunity.triage.dry-run"
            return service.opportunity_triage(args.opportunity_id, value, key)
        values = {
            "value_score": _json_field(args.value_score, "--value-score"),
            "triage_action": _json_field(args.triage_action, "--triage-action"),
            "content": _json_field(args.content, "--content"),
            "dry_run": bool(args.dry_run),
        }
        if args.opportunity_action == "mark":
            values.update(
                {
                    "actor_id": args.actor_id,
                    "expected_version": args.expected_version,
                    "reason_code": args.reason_code,
                    "evidence_ids": args.evidence_ids,
                }
            )
        else:
            values.update(
                {
                    "marker_receipt_id": args.marker_receipt_id,
                    "content_inputs": _json_field(
                        args.content_inputs, "--content-inputs"
                    ),
                }
            )
        value = _merge_payload(_payload(args, stdin), **values)
        key = _validate_idempotency_key(
            args.idempotency_key, required=not args.dry_run
        )
        method = (
            service.opportunity_mark
            if args.opportunity_action == "mark"
            else service.opportunity_draft
        )
        return method(args.opportunity_id, value, key)
    if command == "card-plane":
        if args.card_plane_action == "status":
            return service.card_plane_status()
        if args.card_plane_action == "delivery-eligibility":
            return service.card_plane_delivery_eligibility()
        if args.card_plane_action == "export":
            result = service.card_plane_export()
            if args.output is None:
                return result
            written = _atomic_json(args.output, result["export"])
            written.update(
                {
                    "status": "card_plane_export_written",
                    "truth_state": result["truth_state"],
                    "package_id": result["export"]["package_id"],
                }
            )
            return written
        supplied = _payload(args, stdin)
        if args.card_plane_action == "stage":
            if args.dry_run:
                supplied["dry_run"] = True
            key = _validate_idempotency_key(
                args.idempotency_key, required=not args.dry_run
            ) or "cli.card-plane.stage.dry-run"
            return service.card_plane_stage(supplied, key)
        if args.dry_run:
            supplied["dry_run"] = True
        key = _validate_idempotency_key(
            args.idempotency_key, required=not args.dry_run
        ) or "cli.card-plane.acknowledge.dry-run"
        return service.card_plane_acknowledge(supplied, key)
    if command == "card":
        return service.card(args.identifier)
    if command == "graph":
        return service.graph(args.identifier)
    if command == "sources":
        return service.sources()
    if command == "profile":
        if args.profile_action is None:
            return service.profile(args.learner_id)
        supplied = _payload(args, stdin)
        if args.profile_action == "onboard":
            value = _merge_payload(
                supplied,
                learner_id=args.learner_id,
                known_languages=args.known_languages,
                goals=args.goals,
                privacy_acknowledged=args.privacy_acknowledged,
                voice_preference=args.voice_preference,
                sync_preference=args.sync_preference,
            )
            return _mutation(service, args, "profile.onboard", value)
        value = _merge_payload(
            supplied,
            learner_id=args.learner_id,
            purpose=args.purpose,
            allowed=args.allowed,
        )
        return _mutation(service, args, "profile.consent", value)
    if command == "progress":
        return service.progress(args.learner_id)
    if command == "lesson":
        if args.lesson_action == "show":
            return service.lesson(args.lesson_id)
        supplied = _payload(args, stdin)
        if args.lesson_action == "start":
            value = _merge_payload(
                supplied,
                card_id=args.card_id,
                learner_id=args.learner_id,
                lesson_id=args.lesson_id,
            )
            return _mutation(service, args, "lesson.start", value)
        if args.lesson_action == "step":
            value = _merge_payload(
                supplied,
                lesson_id=args.lesson_id,
                step=args.step,
                observation=_json_field(args.observation, "--observation"),
                expected_version=args.expected_version,
            )
            return _mutation(service, args, "lesson.step", value)
        value = _merge_payload(
            supplied,
            lesson_id=args.lesson_id,
            expected_version=args.expected_version,
        )
        return _mutation(service, args, "lesson.complete", value)
    if command == "practice":
        value = _merge_payload(
            _payload(args, stdin),
            action=args.action,
            card_id=args.card_id,
            learner_id=args.learner_id,
            lesson_id=args.lesson_id,
            stage=args.stage,
            mastery=_json_field(args.mastery, "--mastery"),
            attempt=_json_field(args.attempt, "--attempt"),
            feedback=_json_field(args.feedback, "--feedback"),
            expected_lesson_version=args.expected_lesson_version,
            reversal_of=args.reversal_of,
            reason_code=args.reason_code,
            expected_credit_version=args.expected_credit_version,
        )
        return _mutation(service, args, "practice.record", value)
    if command == "learning-intelligence":
        if args.learning_action == "status":
            return service.learning_intelligence()
        value = _payload(args, stdin)
        if args.learning_action == "select":
            return service.learning_lesson_select(value)
        if args.dry_run:
            supplied_key = _validate_idempotency_key(
                args.idempotency_key, required=False
            )
            return service.learning_intelligence_dry_run(
                args.learning_action, value, supplied_key
            )
        key = _idempotency_key(args)
        method = {
            "consent": service.learning_consent,
            "derive": service.learning_aggregate_derive,
            "withdraw": service.learning_aggregate_withdraw,
            "propose": service.lesson_revision_propose,
            "review": service.lesson_revision_review,
        }[args.learning_action]
        return method(value, key)
    if command == "recommendation":
        if args.recommendation_action == "policy":
            return service.recommendation_policy()
        value = _merge_payload(
            _payload(args, stdin),
            schema_version=(
                "hapa.language.recommendation-request.v1"
                if args.json_payload is None and args.input_path is None
                else None
            ),
            learner_id=args.learner_id,
            as_of=args.as_of,
            limit=args.limit,
            weights=_recommendation_weight_map(args.recommendation_weights),
            dry_run=args.dry_run,
        )
        if args.json_payload is None and args.input_path is None and "weights" not in value:
            value["weights"] = {}
        return service.recommendation_preview(value)
    if command == "trajectory":
        supplied = _payload(args, stdin)
        if args.trajectory_action == "project":
            value = _merge_payload(
                supplied,
                card_id=args.card_id,
                learner_id=args.learner_id,
                target_language=args.target_language,
                known_languages=args.known_languages,
            )
            return service.trajectory_project(value)
        if args.trajectory_action == "propose":
            value = _merge_payload(
                supplied,
                card_id=args.card_id,
                learner_id=args.learner_id,
                target_language=args.target_language,
                known_languages=args.known_languages,
            )
        else:
            value = _merge_payload(
                supplied,
                revision_of=args.revision_of,
                expected_version=args.expected_version,
                status=args.status,
                learner_position=args.learner_position,
                confidence=args.confidence,
                known_languages=args.known_languages,
            )
        if args.dry_run:
            supplied_key = _validate_idempotency_key(
                args.idempotency_key, required=False
            )
            return service.trajectory_dry_run(
                args.trajectory_action, value, supplied_key
            )
        key = _idempotency_key(args)
        if args.trajectory_action == "propose":
            return service.trajectory_hypothesis_propose(value, key)
        return service.trajectory_hypothesis_revise(value, key)
    if command == "reviews":
        return service.reviews(args.learner_id)
    if command == "contributions":
        if args.contribution_action is None:
            return service.contributions()
        supplied = _payload(args, stdin)
        if args.contribution_action == "propose":
            value = _merge_payload(
                supplied,
                card_id=args.card_id,
                author_id=args.author_id,
                proposal=_json_field(args.proposal, "--proposal"),
                contribution_id=args.contribution_id,
            )
            return _mutation(service, args, "contribution.propose", value)
        value = _merge_payload(
            supplied,
            contribution_id=args.contribution_id,
            reviewer_id=args.reviewer_id,
            decision=args.decision,
            note=args.note,
            expected_version=args.expected_version,
        )
        return _mutation(service, args, "contribution.review", value)
    if command == "governance":
        if args.governance_action == "cases":
            return service.governance_review_cases()
        supplied = _payload(args, stdin)
        if args.governance_action == "open":
            value = _merge_payload(
                supplied,
                target_kind=args.target_kind,
                target_id=args.target_id,
                target_version=args.target_version,
                opened_by=args.opened_by,
            )
            if args.dry_run:
                key = _validate_idempotency_key(
                    getattr(args, "idempotency_key", None), required=False
                )
                return service.governance_dry_run("open", value, key)
            return _mutation(service, args, "governance.open", value)
        if args.governance_action == "act":
            value = _merge_payload(
                supplied,
                review_case_id=args.review_case_id,
                expected_version=args.expected_version,
                action=_json_field(args.review_action, "--review-action"),
            )
            if args.dry_run:
                key = _validate_idempotency_key(
                    getattr(args, "idempotency_key", None), required=False
                )
                return service.governance_dry_run("action", value, key)
            return _mutation(service, args, "governance.action", value)
        value = _merge_payload(
            supplied,
            card_id=args.card_id,
            scope=_json_field(args.scope, "--scope"),
            curator=_json_field(args.curator, "--curator"),
        )
        return service.governance_curated_view(value)
    if command == "lineage":
        if args.lineage_action == "conflicts":
            return service.lineage_conflicts()
        if args.lineage_action == "conflict":
            return service.lineage_conflict(args.artifact_id)
        if args.lineage_action == "actions":
            return service.lineage_actions()
        supplied = _payload(args, stdin)
        if args.lineage_action == "act":
            value = _merge_payload(
                supplied,
                schema_version=(
                    "hapa.language.lineage-action-command.v1"
                    if args.json_payload is None and args.input_path is None
                    else None
                ),
                action=args.lineage_kind,
                actor_id=args.actor_id,
                card_id=args.card_id,
                card_version=args.card_version,
                inputs=_json_field(args.inputs, "--inputs"),
                result=_json_field(args.result, "--result"),
                scope=_json_field(args.scope, "--scope"),
                evidence_refs=_json_field(
                    args.evidence_refs, "--evidence-refs"
                ),
                governance_ref=_json_field(
                    args.governance_ref, "--governance-ref"
                ),
                presentation=_json_field(args.presentation, "--presentation"),
                expected_projection_digest=args.expected_projection_digest,
            )
            return _mutation(service, args, "lineage.action", value)
        if args.lineage_action == "publish":
            value = _merge_payload(
                supplied,
                action_id=args.action_id,
                expected_version=args.expected_version,
                mode=args.mode,
                audience=args.audience,
                license=args.license_id,
                identity_mode=args.identity_mode,
            )
            if args.dry_run and value.get("mode", "queue") == "push":
                raise CliError(
                    "invalid_arguments",
                    "lineage publish --dry-run supports queue mode only",
                    400,
                )
            return _mutation(service, args, "lineage.publish", value)
        value = _merge_payload(
            supplied,
            key_id=args.key_id,
            state=args.trust_state,
            reason_code=args.reason_code,
            expected_version=args.expected_version,
        )
        if not value:
            return service.lineage_trust()
        return _mutation(service, args, "lineage.trust", value)
    if command == "events":
        return service.verify_events()
    if command == "export":
        result = service.export_jsonld(args.cards)
        if args.output is not None:
            return _atomic_json(args.output, result["bundle"])
        return result
    if command == "import":
        supplied = _payload(args, stdin)
        bundle = supplied.get("bundle") if set(supplied).issuperset({"bundle"}) else supplied
        return service.verify_jsonld_import({"bundle": bundle, "dry_run": True})
    if command == "sync":
        if args.sync_action == "status":
            return _sync_status(service)
        if args.sync_action == "doctor":
            return service.sync_doctor()
        if args.sync_action == "recovery":
            if args.recovery_action == "status":
                return service.recovery_status()
            if args.recovery_action == "list":
                return service.recovery_snapshots()
            if args.recovery_action == "show":
                return service.recovery_snapshot(args.snapshot_digest)
            supplied_recovery = _payload(args, stdin)
            if "schema_version" not in supplied_recovery:
                supplied_recovery["schema_version"] = (
                    "hapa.language.peer-snapshot-command.v1"
                )
            value = _merge_payload(
                supplied_recovery,
                replica_id=args.replica_id,
                expected_replica_version=args.expected_replica_version,
                snapshot_digest=getattr(args, "snapshot_digest", None),
                target_snapshot_digest=getattr(
                    args, "target_snapshot_digest", None
                ),
                prior_operation_id=getattr(args, "prior_operation_id", None),
            )
            dry_run = bool(args.dry_run)
            key = _validate_idempotency_key(
                args.idempotency_key, required=not dry_run
            ) or ("cli.recovery.%s.dry-run" % args.recovery_action)
            if dry_run:
                return service.recovery_plan(args.recovery_action, value, key)
            return service.recovery_dispatch(args.recovery_action, value, key)
        supplied = _payload(args, stdin)
        method = getattr(service, "sync_%s" % args.sync_action)
        if args.sync_action in {"init", "select", "append", "push", "pull"}:
            dry_run = bool(getattr(args, "dry_run", False))
            if dry_run:
                supplied = dict(supplied)
                supplied["dry_run"] = True
            key = _validate_idempotency_key(
                getattr(args, "idempotency_key", None), required=not dry_run
            )
            return method(
                supplied,
                key or ("cli.sync.%s.dry-run" % args.sync_action),
            )
        return method(supplied)
    if command == "backup":
        if args.backup_action == "status":
            return service.backup_status()
        if args.backup_action == "create":
            supplied_key = _validate_idempotency_key(
                getattr(args, "idempotency_key", None), required=not args.dry_run
            )
            command_value: Dict[str, Any] = {
                "dry_run": bool(args.dry_run),
                "acknowledge_private_plaintext": bool(
                    args.acknowledge_private_plaintext
                ),
            }
            if args.destination is not None:
                command_value["destination"] = args.destination
            return service.backup_create(
                command_value,
                supplied_key or "cli.backup.dry-run",
            )
        if args.backup_action == "verify":
            return service.backup_verify({"path": args.path})
        return service.backup_restore({"path": args.path, "dry_run": True})
    if command == "doctor":
        return _doctor(service)
    if command == "smoke":
        from .smoke import run_smoke

        return run_smoke(data_root=Path(args.data_root).expanduser() if args.data_root else asset_root("data"))
    if command == "init":
        readiness = service.readiness()
        return {
            "ok": readiness["ok"],
            "status": "initialized" if readiness["ok"] else "degraded",
            "readiness": readiness,
            "event_history": service.verify_events(),
        }
    raise CliError("unsupported_command", "command is unsupported", 400)


def _write(value: Mapping[str, Any], stream: TextIO, *, pretty: bool) -> None:
    if not value:
        return
    stream.write(
        json.dumps(
            value,
            ensure_ascii=False,
            allow_nan=False,
            indent=2 if pretty else None,
            separators=None if pretty else (",", ":"),
            sort_keys=True,
        )
        + "\n"
    )
    stream.flush()


def main(
    argv: Optional[Sequence[str]] = None,
    *,
    stdin: Optional[TextIO] = None,
    stdout: Optional[TextIO] = None,
    stderr: Optional[TextIO] = None,
) -> int:
    """Run one CLI command and return a process-compatible exit status."""

    incoming = stdin or sys.stdin
    outgoing = stdout or sys.stdout
    errors = stderr or sys.stderr
    pretty = False
    try:
        args = _parser().parse_args(argv)
        pretty = args.pretty
        result = _dispatch(args, incoming, outgoing)
        if result and result.get("ok") is not True:
            _write(result, errors, pretty=pretty)
            return 1
        _write(result, outgoing, pretty=pretty)
        return 0
    except CliError as exc:
        _write(exc.as_result(), errors, pretty=pretty)
        return 2 if exc.code in {"invalid_arguments", "invalid_json", "input_unavailable"} else 1
    except Exception as exc:  # final adapter boundary; never leak paths or a traceback
        try:
            from .backup import BackupError
            from .service import RecoveryServiceError, ServiceError
            from .storage import StorageError

            if isinstance(exc, RecoveryServiceError):
                result = exc.payload
            elif isinstance(exc, ServiceError):
                result = {"ok": False, "error": exc.as_dict()}
            elif isinstance(exc, StorageError):
                result = {
                    "ok": False,
                    "error": {
                        "code": "storage_error",
                        "message": "local storage operation failed",
                        "status": 503,
                    },
                }
            elif isinstance(exc, BackupError):
                result = {
                    "ok": False,
                    "error": {
                        "code": "backup_error",
                        "message": "backup operation failed",
                        "status": 409,
                    },
                }
            else:
                result = {
                    "ok": False,
                    "error": {
                        "code": "operation_failed",
                        "message": "command could not be completed",
                        "status": 500,
                    },
                }
        except Exception:
            result = {
                "ok": False,
                "error": {
                    "code": "operation_failed",
                    "message": "command could not be completed",
                    "status": 500,
                },
            }
        _write(result, errors, pretty=pretty)
        return 1
