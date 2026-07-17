import argparse
import unittest

from hapa_language.cli import _parser
from hapa_language.service import ROUTE_INVENTORY


# Every advertised HTTP operation has a parseable operator/agent CLI surface.
# The automatic session bootstrap maps to ``bootstrap`` because the browser
# performs the exact first-party metadata handshake while the CLI starts the
# same loopback service without receiving browser authority.
CLI_ROUTE_PARITY = {
    ("GET", "/health"): ("health",),
    ("POST", "/session/bootstrap"): ("bootstrap",),
    ("GET", "/capabilities"): ("capabilities",),
    ("GET", "/v1/routes"): ("routes",),
    ("GET", "/v1/status"): ("status",),
    ("GET", "/v1/server/status"): ("server", "status"),
    ("POST", "/v1/server/bootstrap"): ("server", "bootstrap"),
    ("POST", "/v1/server/stop"): ("server", "stop"),
    ("GET", "/v1/readiness"): ("readiness",),
    ("GET", "/v1/cards"): ("cards",),
    ("GET", "/v1/cards/{card}"): ("card", "C01"),
    ("GET", "/v1/data-foundation/status"): ("data", "status"),
    ("GET", "/v1/data-foundation/capacity-reservations"): (
        "data",
        "capacity",
        "status",
    ),
    ("GET", "/v1/data-foundation/hybrid-projection"): (
        "data",
        "hybrid",
        "status",
    ),
    ("GET", "/v1/data-foundation/current-refresh"): ("data", "current", "status"),
    ("GET", "/v1/data-foundation/source-locks"): (
        "data",
        "source-locks",
        "status",
    ),
    ("GET", "/v1/data-foundation/current-refresh/jobs"): (
        "data",
        "current",
        "jobs",
    ),
    ("GET", "/v1/data-foundation/current-refresh/jobs/{job_id}"): (
        "data",
        "current",
        "show",
        "current-refresh-job:sha256:" + "0" * 64,
    ),
    ("POST", "/v1/data-foundation/current-refresh/jobs"): (
        "data",
        "current",
        "plan",
        "--dry-run",
    ),
    ("POST", "/v1/data-foundation/current-refresh/jobs/{job_id}/actions"): (
        "data",
        "current",
        "cancel",
        "current-refresh-job:sha256:" + "0" * 64,
        "--expected-state",
        "queued",
        "--expected-version",
        "2",
        "--dry-run",
    ),
    ("GET", "/v1/data-foundation/wiktionary-acquisition"): (
        "data",
        "wiktionary",
        "status",
    ),
    ("GET", "/v1/data-foundation/wiktionary-acquisition/jobs"): (
        "data",
        "wiktionary",
        "jobs",
    ),
    ("GET", "/v1/data-foundation/wiktionary-acquisition/jobs/{job_id}"): (
        "data",
        "wiktionary",
        "show",
        "wiktionary-acquisition-job:sha256:" + "0" * 64,
    ),
    ("POST", "/v1/data-foundation/wiktionary-acquisition/jobs"): (
        "data",
        "wiktionary",
        "plan",
        "--dry-run",
    ),
    ("POST", "/v1/data-foundation/wiktionary-acquisition/jobs/{job_id}/actions"): (
        "data",
        "wiktionary",
        "cancel",
        "wiktionary-acquisition-job:sha256:" + "0" * 64,
        "--expected-state",
        "queued",
        "--expected-version",
        "2",
        "--dry-run",
    ),
    ("GET", "/v1/data-foundation/catalog"): ("data", "catalog"),
    ("GET", "/v1/data-foundation/jobs"): ("data", "jobs"),
    ("GET", "/v1/lexicon/search"): (
        "data",
        "search",
        "fixture",
        "--language",
        "it",
    ),
    ("POST", "/v1/full-data-backup/create"): (
        "data",
        "full-backup",
        "create",
        "--backup-id",
        "fixture-backup",
    ),
    ("POST", "/v1/full-data-backup/verify"): (
        "data",
        "full-backup",
        "verify",
        "--backup-id",
        "fixture-backup",
    ),
    ("GET", "/v1/opportunities"): ("opportunities", "list"),
    ("GET", "/v1/opportunities/{id}"): (
        "opportunities",
        "show",
        "opportunity:fixture",
    ),
    ("POST", "/v1/opportunities/discover"): (
        "opportunities",
        "discover",
    ),
    ("POST", "/v1/opportunities/rank"): ("opportunities", "rank"),
    ("POST", "/v1/opportunities/{id}/triage"): (
        "opportunities",
        "triage",
        "opportunity:fixture",
    ),
    ("POST", "/v1/opportunities/{id}/mark"): (
        "opportunities",
        "mark",
        "opportunity:fixture",
    ),
    ("POST", "/v1/opportunities/{id}/draft"): (
        "opportunities",
        "draft",
        "opportunity:fixture",
    ),
    ("GET", "/v1/card-plane/status"): ("card-plane", "status"),
    ("GET", "/v1/card-plane/delivery-eligibility"): (
        "card-plane",
        "delivery-eligibility",
    ),
    ("GET", "/v1/card-plane/export"): ("card-plane", "export"),
    ("POST", "/v1/card-plane/stage"): ("card-plane", "stage"),
    ("POST", "/v1/card-plane/acknowledge"): (
        "card-plane",
        "acknowledge",
    ),
    ("GET", "/v1/sources"): ("sources",),
    ("GET", "/v1/graph/{card}"): ("graph", "C01"),
    ("GET", "/v1/profile"): ("profile",),
    ("POST", "/v1/profile/onboarding"): ("profile", "onboard"),
    ("POST", "/v1/profile/consent"): ("profile", "consent"),
    ("GET", "/v1/progress"): ("progress",),
    ("GET", "/v1/lessons/{lesson}"): (
        "lesson",
        "show",
        "--lesson-id",
        "lesson:fixture",
    ),
    ("POST", "/v1/lessons/start"): ("lesson", "start"),
    ("POST", "/v1/lessons/step"): ("lesson", "step"),
    ("POST", "/v1/lessons/complete"): ("lesson", "complete"),
    ("POST", "/v1/practice"): ("practice",),
    ("GET", "/v1/learning-intelligence"): ("learning-intelligence", "status"),
    ("POST", "/v1/learning-intelligence/consent"): (
        "learning-intelligence",
        "consent",
    ),
    ("POST", "/v1/learning-intelligence/aggregates/derive"): (
        "learning-intelligence",
        "derive",
    ),
    ("POST", "/v1/learning-intelligence/aggregates/withdraw"): (
        "learning-intelligence",
        "withdraw",
    ),
    ("POST", "/v1/learning-intelligence/lesson-revisions/propose"): (
        "learning-intelligence",
        "propose",
    ),
    ("POST", "/v1/learning-intelligence/lesson-revisions/review"): (
        "learning-intelligence",
        "review",
    ),
    ("POST", "/v1/learning-intelligence/lesson-selection"): (
        "learning-intelligence",
        "select",
    ),
    ("GET", "/v1/recommendations/policy"): ("recommendation", "policy"),
    ("POST", "/v1/recommendations/preview"): ("recommendation", "preview"),
    ("POST", "/v1/trajectories/project"): ("trajectory", "project"),
    ("POST", "/v1/trajectories/hypotheses/propose"): (
        "trajectory",
        "propose",
    ),
    ("POST", "/v1/trajectories/hypotheses/revise"): (
        "trajectory",
        "revise",
    ),
    ("GET", "/v1/reviews"): ("reviews",),
    ("GET", "/v1/contributions"): ("contributions",),
    ("POST", "/v1/contributions/propose"): ("contributions", "propose"),
    ("POST", "/v1/contributions/review"): ("contributions", "review"),
    ("GET", "/v1/governance/review-cases"): ("governance", "cases"),
    ("POST", "/v1/governance/review-cases/open"): ("governance", "open"),
    ("POST", "/v1/governance/review-cases/actions"): ("governance", "act"),
    ("POST", "/v1/governance/curated-views/project"): ("governance", "view"),
    ("GET", "/v1/events/verify"): ("events", "verify"),
    ("GET", "/v1/interchange/export"): ("export",),
    ("POST", "/v1/interchange/import/verify"): ("import", "--dry-run"),
    ("GET", "/v1/sync/status"): ("sync", "status"),
    ("GET", "/v1/sync/doctor"): ("sync", "doctor"),
    ("POST", "/v1/sync/init"): ("sync", "init"),
    ("POST", "/v1/sync/catalog"): ("sync", "catalog"),
    ("POST", "/v1/sync/select"): ("sync", "select"),
    ("POST", "/v1/sync/append"): ("sync", "append"),
    ("POST", "/v1/sync/verify"): ("sync", "verify"),
    ("POST", "/v1/sync/inspect"): ("sync", "inspect"),
    ("POST", "/v1/sync/push"): ("sync", "push"),
    ("POST", "/v1/sync/pull"): ("sync", "pull"),
    ("GET", "/v1/sync/recovery"): ("sync", "recovery", "status"),
    ("GET", "/v1/sync/snapshots"): ("sync", "recovery", "list"),
    ("GET", "/v1/sync/snapshots/{digest}"): (
        "sync", "recovery", "show", "0" * 64,
    ),
    ("POST", "/v1/sync/snapshots/verify"): ("sync", "recovery", "verify"),
    ("POST", "/v1/sync/materialize"): ("sync", "recovery", "materialize"),
    ("POST", "/v1/sync/recovery/retry"): ("sync", "recovery", "retry"),
    ("POST", "/v1/sync/recovery/rebase"): ("sync", "recovery", "rebase"),
    ("POST", "/v1/sync/recovery/discard"): ("sync", "recovery", "discard"),
    ("GET", "/v1/lineage/conflicts"): ("lineage", "conflicts"),
    ("GET", "/v1/lineage/conflicts/{artifact_id}"): (
        "lineage",
        "conflict",
        "artifact:fixture",
    ),
    ("GET", "/v1/lineage/actions"): ("lineage", "actions"),
    ("POST", "/v1/lineage/actions"): ("lineage", "act"),
    ("POST", "/v1/lineage/publish"): ("lineage", "publish"),
    ("GET", "/v1/lineage/trust"): ("lineage", "trust"),
    ("POST", "/v1/lineage/trust"): (
        "lineage",
        "trust",
        "--key-id",
        "key:fixture",
    ),
    ("GET", "/v1/backup/status"): ("backup", "status"),
    ("POST", "/v1/backup/create"): ("backup", "create"),
    ("POST", "/v1/backup/verify"): ("backup", "verify", "fixture-backup"),
    ("POST", "/v1/backup/restore"): (
        "backup",
        "restore",
        "fixture-backup",
        "--dry-run",
    ),
}


class VerificationSurfaceTests(unittest.TestCase):
    def test_every_advertised_route_has_one_parseable_cli_surface(self):
        inventory = {(method, path) for method, path, _auth, _mutation, _status in ROUTE_INVENTORY}
        self.assertEqual(len(ROUTE_INVENTORY), 105)
        self.assertEqual(len(inventory), len(ROUTE_INVENTORY))
        self.assertEqual(set(CLI_ROUTE_PARITY), inventory)

        parser = _parser()
        for route, arguments in CLI_ROUTE_PARITY.items():
            with self.subTest(route=route):
                parsed = parser.parse_args(list(arguments))
                self.assertIsInstance(parsed, argparse.Namespace)
                self.assertEqual(parsed.command, arguments[0])

    def test_all_advertised_cli_mutations_expose_replay_and_dry_run_controls(self):
        parser = _parser()
        mutation_routes = [
            (method, path)
            for method, path, _auth, mutation, _status in ROUTE_INVENTORY
            if mutation
        ]
        self.assertEqual(len(mutation_routes), 43)
        for route in mutation_routes:
            if route == ("POST", "/session/bootstrap"):
                continue
            with self.subTest(route=route):
                parsed = parser.parse_args(list(CLI_ROUTE_PARITY[route]))
                self.assertTrue(hasattr(parsed, "idempotency_key"))
                self.assertTrue(hasattr(parsed, "dry_run"))


if __name__ == "__main__":
    unittest.main()
