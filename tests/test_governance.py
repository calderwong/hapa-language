import copy
import json
import multiprocessing
from pathlib import Path
import tempfile
import time
import unittest
from unittest import mock

from hapa_language.contracts import ContractError, identity_fixture
from hapa_language.domain.claims import validate_claim
from hapa_language.domain.governance import (
    REVIEW_ACTIONS,
    append_review_action,
    build_curated_view,
    make_review_target,
    open_review_case,
    project_review_case,
    review_case_id_for,
    validate_review_case,
)
import hapa_language.domain.governance as governance
from hapa_language.mutation_lock import CrossProcessMutationLock, MutationLockTimeout


ROOT = Path(__file__).resolve().parents[1]


def _locked_increment(lock_path, counter_path, queue):
    try:
        with CrossProcessMutationLock(lock_path, timeout_seconds=2):
            value = int(Path(counter_path).read_text(encoding="utf-8"))
            time.sleep(0.04)
            Path(counter_path).write_text(str(value + 1), encoding="utf-8")
        queue.put("ok")
    except Exception as exc:  # pragma: no cover - sent to the parent for assertion
        queue.put(type(exc).__name__ + ":" + str(exc))


def _contended_lock(lock_path, queue):
    try:
        with CrossProcessMutationLock(lock_path, timeout_seconds=0.08, poll_seconds=0.01):
            queue.put("unexpected")
    except MutationLockTimeout:
        queue.put("timeout")


def _scope(communities=None, registers=None):
    return {
        "languages": ["ja"],
        "regions": ["JP"],
        "communities": list(communities or ["kansai", "tokyo"]),
        "age_groups": ["adult"],
        "registers": list(registers or ["casual", "formal"]),
        "interaction_contexts": ["conversation"],
        "media": ["text"],
        "time": {"as_of": "2026-07-15"},
    }


def _actor(actor_id, *roles, authority_scope=None):
    return {
        "actor_id": actor_id,
        "declared_roles": list(roles or ("reviewer",)),
        "declared_authority": {
            "status": "declared_not_verified",
            "review_domain": "Japanese deixis",
            "scope": copy.deepcopy(authority_scope or _scope()),
        },
        "conflict_disclosures": [],
    }


def _empty_dissent():
    return {"statement": None, "competing_claim_ids": []}


def _command(
    action,
    actor,
    scope,
    previous,
    *,
    facet=None,
    evidence=None,
    needed=None,
    dissent=None,
    resolves=None,
    reason=None,
):
    fixed = {
        "challenge": "disputed",
        "deprecate": "deprecated",
        "accept_for_teaching": "accepted_for_teaching",
    }
    return {
        "action": action,
        "actor": actor,
        "scope": copy.deepcopy(scope),
        "facet": facet if action == "attest" else fixed.get(action),
        "reason": reason or ("Scoped %s decision" % action),
        "evidence_ids": list(["evidence:registered"] if evidence is None else evidence),
        "needed_evidence": list(
            (["Additional situated evidence"] if action in {"challenge", "defer"} else [])
            if needed is None else needed
        ),
        "dissent": copy.deepcopy(dissent or _empty_dissent()),
        "resolves_action_ids": list(resolves or []),
        "previous_action_id": previous,
        "extensions": {},
    }


def _claim(number=1, author="actor:origin"):
    identity = identity_fixture("claim", "00000000-0000-4000-8000-%012d" % number)
    scope = _scope()
    return {
        "identity": identity,
        "subject_id": "hapa://hapa.language/contrast_set/00000000-0000-4000-8000-000000000099",
        "relation": "candidate_statement",
        "object": {"kind": "textual_hypothesis", "text": "A scoped candidate account."},
        "scope": scope,
        "author": {"actor_id": author, "roles": ["researcher"]},
        "evidence": ["source:fixture-1"],
        "confidence": {"value": 0.5, "basis": "fixture", "uncertainty": "community review missing"},
        "validation_facets": [
            {
                "facet": "candidate",
                "actor_id": author,
                "authority_role": "researcher",
                "event_id": "event:fixture-candidate-%d" % number,
                "evidence_ids": ["source:fixture-1"],
                "scope": scope,
            }
        ],
        "competes_with": [],
        "supersedes": [],
        "retracts": [],
        "origin_kind": "human_authored",
        "extensions": {},
    }


def _target_from_claim(claim, card_id="C01"):
    normalized = validate_claim(claim)
    return make_review_target(
        kind="claim",
        target_id=normalized["identity"]["global_id"],
        target_version=normalized["identity"]["version"],
        card_id=card_id,
        origin_actor_id=normalized["author"]["actor_id"],
        target_snapshot=normalized,
        commit_status="committed",
        base_status="candidate",
        base_scope=normalized["scope"],
        base_validation_facets=normalized["validation_facets"],
        competing_claim_ids=normalized["competes_with"],
    )


class GovernanceDomainTests(unittest.TestCase):
    def setUp(self):
        self.claim = validate_claim(_claim())
        self.case = open_review_case(
            _target_from_claim(self.claim),
            opened_by="actor:case-steward",
            opened_at="2026-07-15T12:00:00Z",
        )

    def _append(
        self, case, action, actor, scope, key, *, facet=None, dissent=None,
        evidence=None, needed=None, resolves=None,
    ):
        previous = case["actions"][-1]["action_id"] if case["actions"] else None
        result = append_review_action(
            case,
            _command(
                action,
                actor,
                scope,
                previous,
                facet=facet,
                dissent=dissent,
                evidence=evidence,
                needed=needed,
                resolves=resolves,
            ),
            idempotency_key=key,
            occurred_at="2026-07-15T12:00:%02dZ" % ((len(case["actions"]) + 1) % 60),
        )
        return result

    def _community_attested(self, case=None, actor_id="actor:community-attester"):
        value = self.case if case is None else case
        return self._append(
            value,
            "attest",
            _actor(actor_id, "community_reviewer"),
            value["target"]["base_scope"],
            "community-attest-%s" % actor_id.rsplit(":", 1)[-1],
            facet="community_attested",
            evidence=["evidence:community-review"],
        )["review_case"]

    def _teaching_command(self, case, actor_id="actor:teaching-curator", scope=None, evidence=None):
        return _command(
            "accept_for_teaching",
            _actor(actor_id, "teaching_curator", authority_scope=scope or case["target"]["base_scope"]),
            scope or case["target"]["base_scope"],
            case["actions"][-1]["action_id"] if case["actions"] else None,
            evidence=evidence or ["evidence:pedagogy-review", "rights:cc-by-4.0"],
        )

    def test_case_and_action_ids_are_deterministic_and_replay_is_exact(self):
        duplicate = open_review_case(
            _target_from_claim(self.claim),
            opened_by="actor:different-local-steward",
            opened_at="2026-07-15T12:00:01Z",
        )
        self.assertEqual(self.case["review_case_id"], duplicate["review_case_id"])
        self.assertEqual(
            self.case["review_case_id"],
            review_case_id_for("claim", self.claim["identity"]["global_id"], "1.0.0"),
        )
        command = _command(
            "attest",
            _actor("actor:independent", "domain_expert"),
            _scope(),
            None,
            facet="expert_reviewed",
            evidence=["source:fixture-2"],
        )
        first = append_review_action(
            self.case,
            command,
            idempotency_key="governance-attest-001",
            occurred_at="2026-07-15T12:01:00Z",
        )
        replay = append_review_action(
            first["review_case"],
            command,
            idempotency_key="governance-attest-001",
            occurred_at="2029-01-01T00:00:00Z",
        )
        self.assertFalse(first["idempotent"])
        self.assertTrue(replay["idempotent"])
        self.assertEqual(first["action"], replay["action"])
        self.assertEqual(len(replay["review_case"]["actions"]), 1)

        changed = copy.deepcopy(command)
        changed["reason"] = "Changed payload under the same key"
        with self.assertRaisesRegex(ContractError, "idempotency_conflict"):
            append_review_action(
                replay["review_case"],
                changed,
                idempotency_key="governance-attest-001",
                occurred_at="2026-07-15T12:02:00Z",
            )

    def test_all_seven_actions_reduce_without_erasing_plural_history(self):
        case = self.case
        seen = []
        result = self._append(
            case,
            "attest",
            _actor("actor:attester", "community_reviewer"),
            _scope(),
            "a-1",
            facet="community_attested",
            evidence=["source:fixture-2"],
        )
        case = result["review_case"]; seen.append("attest")
        result = self._append(
            case,
            "challenge",
            _actor("actor:challenger", "community_reviewer"),
            _scope(),
            "a-2",
            dissent={
                "statement": "A regional account may differ.",
                "competing_claim_ids": ["hapa://hapa.language/claim/00000000-0000-4000-8000-000000000002"],
            },
            evidence=["source:fixture-3"],
        )
        case = result["review_case"]; seen.append("challenge")
        tokyo_scope = _scope(communities=["tokyo"])
        challenge_id = case["actions"][-1]["action_id"]
        result = self._append(
            case, "narrow", _actor("actor:narrower", "reviewer"), tokyo_scope, "a-3",
            resolves=[challenge_id],
        )
        case = result["review_case"]; seen.append("narrow")
        result = self._append(case, "defer", _actor("actor:steward", "reviewer"), tokyo_scope, "a-4")
        case = result["review_case"]; seen.append("defer")
        result = self._append(case, "deprecate", _actor("actor:moderator", "moderator"), tokyo_scope, "a-5")
        case = result["review_case"]; seen.append("deprecate")
        deprecated = project_review_case(case)
        self.assertTrue(deprecated["serving_excluded"])
        self.assertEqual(deprecated["status"], "deprecated")

        reinstated_scope = _scope(communities=["tokyo"], registers=["formal"])
        defer_id = case["actions"][-2]["action_id"]
        deprecate_id = case["actions"][-1]["action_id"]
        result = self._append(
            case, "narrow", _actor("actor:narrower-2", "reviewer"), reinstated_scope, "a-6",
            resolves=[defer_id, deprecate_id],
        )
        case = result["review_case"]
        result = self._append(
            case,
            "accept_for_teaching",
            _actor("actor:teaching-curator", "teaching_curator"),
            reinstated_scope,
            "a-7",
            evidence=["evidence:pedagogy-review", "rights:cc-by-4.0"],
        )
        case = result["review_case"]; seen.append("accept_for_teaching")
        accepted = project_review_case(case)
        self.assertTrue(accepted["teaching_accepted"])
        self.assertFalse(accepted["serving_excluded"])
        self.assertEqual(
            {row["facet"] for row in accepted["validation_facets"]},
            {"candidate", "community_attested", "disputed", "deprecated", "accepted_for_teaching"},
        )
        self.assertEqual(len(accepted["dissent"]), 1)
        self.assertEqual(accepted["authority_status"], "declared_not_verified")

        result = self._append(case, "retract", _actor("actor:origin", "researcher"), reinstated_scope, "a-8")
        case = result["review_case"]; seen.append("retract")
        final = project_review_case(case)
        self.assertTrue(final["terminal"])
        self.assertTrue(final["serving_excluded"])
        self.assertFalse(final["teaching_accepted"])
        self.assertEqual(set(seen), set(REVIEW_ACTIONS))
        with self.assertRaisesRegex(ContractError, "terminal_review_case"):
            self._append(case, "challenge", _actor("actor:appeal"), reinstated_scope, "a-9", dissent={
                "statement": "Attempted same-target resurrection.",
                "competing_claim_ids": ["hapa://hapa.language/claim/00000000-0000-4000-8000-000000000002"],
            })

    def test_origin_verifier_settler_are_separate_and_authority_is_only_declared(self):
        origin_attest = _command(
            "attest", _actor("actor:origin", "domain_expert"), _scope(), None,
            facet="expert_reviewed", evidence=["source:fixture-2"],
        )
        with self.assertRaisesRegex(ContractError, "origin_action_forbidden"):
            append_review_action(self.case, origin_attest, idempotency_key="bad-origin", occurred_at="2026-07-15T12:01:00Z")

        no_attestation = _command(
            "accept_for_teaching", _actor("actor:curator", "teaching_curator"), _scope(), None,
            evidence=["evidence:pedagogy-review", "rights:cc-by-4.0"],
        )
        with self.assertRaisesRegex(ContractError, "community_attestation_required"):
            append_review_action(self.case, no_attestation, idempotency_key="bad-no-attest", occurred_at="2026-07-15T12:01:00Z")

        wrong_authority = _actor("actor:reviewer", "domain_expert")
        wrong_authority["declared_authority"]["status"] = "verified"
        with self.assertRaisesRegex(ContractError, "authority_status"):
            append_review_action(
                self.case,
                _command("attest", wrong_authority, _scope(), None, facet="expert_reviewed"),
                idempotency_key="bad-authority",
                occurred_at="2026-07-15T12:01:00Z",
            )

    def test_contribution_can_be_reviewed_but_never_directly_accepted_for_teaching(self):
        proposal = {"contribution_id": "contribution:fixture", "status": "proposed", "statement": "candidate"}
        target = make_review_target(
            kind="contribution",
            target_id="contribution:fixture",
            target_version="1",
            card_id="C01",
            origin_actor_id="actor:contributor",
            target_snapshot=proposal,
            commit_status="draft",
            base_status="proposed",
            base_scope=_scope(),
            base_validation_facets=[],
            competing_claim_ids=[],
        )
        case = open_review_case(target, opened_by="actor:steward", opened_at="2026-07-15T12:00:00Z")
        attested = append_review_action(
            case,
            _command(
                "attest", _actor("actor:reviewer", "domain_expert"), _scope(), None,
                facet="expert_reviewed", evidence=["source:fixture-2"],
            ),
            idempotency_key="proposal-attest",
            occurred_at="2026-07-15T12:01:00Z",
        )["review_case"]
        with self.assertRaisesRegex(ContractError, "contribution_promotion_forbidden"):
            append_review_action(
                attested,
                _command(
                    "accept_for_teaching",
                    _actor("actor:curator", "teaching_curator"),
                    _scope(),
                    attested["actions"][-1]["action_id"],
                    evidence=["evidence:pedagogy-review", "rights:cc-by-4.0"],
                ),
                idempotency_key="proposal-promote",
                occurred_at="2026-07-15T12:02:00Z",
            )

    def test_unknown_fields_scope_broadening_stale_heads_and_partial_retraction_fail_closed(self):
        value = copy.deepcopy(self.case)
        value["surprise"] = True
        with self.assertRaisesRegex(ContractError, "unknown_field"):
            validate_review_case(value)

        narrow = _scope(communities=["tokyo"])
        narrowed = self._append(self.case, "narrow", _actor("actor:narrower"), narrow, "scope-1")["review_case"]
        broader = _command("defer", _actor("actor:reviewer"), _scope(), narrowed["actions"][-1]["action_id"])
        with self.assertRaisesRegex(ContractError, "review_scope"):
            append_review_action(narrowed, broader, idempotency_key="scope-2", occurred_at="2026-07-15T12:02:00Z")
        stale = _command("defer", _actor("actor:reviewer"), narrow, None)
        with self.assertRaisesRegex(ContractError, "stale_review_case"):
            append_review_action(narrowed, stale, idempotency_key="stale", occurred_at="2026-07-15T12:02:00Z")
        partial = _scope(communities=["tokyo"], registers=["formal"])
        with self.assertRaisesRegex(ContractError, "retraction_scope"):
            self._append(narrowed, "retract", _actor("actor:origin"), partial, "partial-retract")

    def test_authority_scope_role_matrix_and_registered_evidence_are_mandatory(self):
        limited = _scope(communities=["tokyo"])
        actor = _actor("actor:limited", "domain_expert", authority_scope=limited)
        with self.assertRaisesRegex(ContractError, "authority_scope"):
            append_review_action(
                self.case,
                _command("attest", actor, _scope(), None, facet="expert_reviewed"),
                idempotency_key="limited-authority",
                occurred_at="2026-07-15T12:01:00Z",
            )

        with self.assertRaisesRegex(ContractError, "attestation_role"):
            append_review_action(
                self.case,
                _command(
                    "attest", _actor("actor:wrong-role", "domain_expert"), _scope(), None,
                    facet="community_attested",
                ),
                idempotency_key="wrong-role",
                occurred_at="2026-07-15T12:01:00Z",
            )

        with self.assertRaisesRegex(ContractError, "registered_evidence_reference"):
            append_review_action(
                self.case,
                _command(
                    "attest", _actor("actor:bad-reference", "domain_expert"), _scope(), None,
                    facet="expert_reviewed", evidence=["unregistered-reference"],
                ),
                idempotency_key="bad-evidence-reference",
                occurred_at="2026-07-15T12:01:00Z",
            )

        for action, facet in (("attest", "expert_reviewed"), ("narrow", None), ("deprecate", None)):
            scope = _scope(communities=["tokyo"]) if action == "narrow" else _scope()
            role = "domain_expert" if action == "attest" else "reviewer"
            with self.subTest(action=action), self.assertRaisesRegex(ContractError, "registered_evidence_required"):
                append_review_action(
                    self.case,
                    _command(action, _actor("actor:%s" % action, role), scope, None, facet=facet, evidence=[]),
                    idempotency_key="missing-evidence-%s" % action,
                    occurred_at="2026-07-15T12:01:00Z",
                )

        with self.assertRaisesRegex(ContractError, "needed_evidence"):
            append_review_action(
                self.case,
                _command("defer", _actor("actor:defer"), _scope(), None, needed=[]),
                idempotency_key="missing-needed-defer",
                occurred_at="2026-07-15T12:01:00Z",
            )
        with self.assertRaisesRegex(ContractError, "related_claim_required"):
            append_review_action(
                self.case,
                _command(
                    "challenge", _actor("actor:challenge"), _scope(), None,
                    dissent={"statement": "A challenge without a related claim.", "competing_claim_ids": []},
                ),
                idempotency_key="missing-related-claim",
                occurred_at="2026-07-15T12:01:00Z",
            )

    def test_unresolved_blockers_require_explicit_scoped_narrowing_and_never_auto_resolve(self):
        case = self._community_attested()
        challenged = self._append(
            case,
            "challenge",
            _actor("actor:challenger"),
            _scope(),
            "blocker-challenge",
            dissent={
                "statement": "A competing account remains unresolved.",
                "competing_claim_ids": ["hapa://hapa.language/claim/00000000-0000-4000-8000-000000000002"],
            },
            evidence=["evidence:counterexample"],
            needed=["Independent community examples"],
        )["review_case"]
        with self.assertRaisesRegex(ContractError, "unresolved_review_decision"):
            append_review_action(
                challenged,
                self._teaching_command(challenged),
                idempotency_key="blocked-accept",
                occurred_at="2026-07-15T12:03:00Z",
            )

        challenge_id = challenged["actions"][-1]["action_id"]
        tokyo_scope = _scope(communities=["tokyo"])
        with self.assertRaisesRegex(ContractError, "resolver_conflict"):
            self._append(
                challenged, "narrow", _actor("actor:challenger"), tokyo_scope,
                "self-resolve", resolves=[challenge_id],
            )
        with self.assertRaisesRegex(ContractError, "resolver_conflict"):
            self._append(
                challenged, "narrow", _actor("actor:community-attester"), tokyo_scope,
                "sole-attester-resolve", resolves=[challenge_id],
            )
        with self.assertRaisesRegex(ContractError, "unknown_resolution"):
            self._append(
                challenged, "narrow", _actor("actor:resolver"), tokyo_scope,
                "unknown-resolve", resolves=["review-action:00000000-0000-4000-8000-000000000099"],
            )

        resolved = self._append(
            challenged, "narrow", _actor("actor:resolver"), tokyo_scope,
            "resolve-challenge", resolves=[challenge_id],
        )["review_case"]
        projection = project_review_case(resolved)
        self.assertEqual(projection["unresolved_decisions"], [])
        self.assertEqual(projection["resolved_decisions"][0]["resolved_by_action_id"], resolved["actions"][-1]["action_id"])

        for actor_id in ("actor:community-attester", "actor:challenger", "actor:resolver"):
            with self.subTest(actor_id=actor_id), self.assertRaisesRegex(ContractError, "settler_history_conflict"):
                append_review_action(
                    resolved,
                    self._teaching_command(resolved, actor_id=actor_id, scope=tokyo_scope),
                    idempotency_key="history-settle-%s" % actor_id.rsplit(":", 1)[-1],
                    occurred_at="2026-07-15T12:04:00Z",
                )

        accepted = append_review_action(
            resolved,
            self._teaching_command(resolved, scope=tokyo_scope),
            idempotency_key="resolved-accept",
            occurred_at="2026-07-15T12:04:00Z",
        )["review_case"]
        self.assertTrue(project_review_case(accepted)["teaching_accepted"])

    def test_resolution_must_overlap_and_uncited_blockers_remain_active(self):
        case = self._community_attested()
        kansai = _scope(communities=["kansai"])
        challenged = self._append(
            case, "challenge", _actor("actor:kansai-challenger", authority_scope=kansai), kansai,
            "kansai-challenge",
            dissent={
                "statement": "Kansai evidence conflicts.",
                "competing_claim_ids": ["hapa://hapa.language/claim/00000000-0000-4000-8000-000000000002"],
            },
            evidence=["evidence:kansai-counterexample"],
            needed=["Kansai panel"],
        )["review_case"]
        challenge_id = challenged["actions"][-1]["action_id"]
        tokyo = _scope(communities=["tokyo"])
        with self.assertRaisesRegex(ContractError, "resolution_scope"):
            self._append(
                challenged, "narrow", _actor("actor:resolver", authority_scope=tokyo), tokyo,
                "nonoverlap-resolve", resolves=[challenge_id],
            )

        deferred = self._append(
            challenged, "defer", _actor("actor:steward"), _scope(), "second-blocker",
            needed=["Rights review"],
        )["review_case"]
        defer_id = deferred["actions"][-1]["action_id"]
        narrowed = self._append(
            deferred, "narrow", _actor("actor:resolver"), kansai, "only-one-cited",
            resolves=[challenge_id],
        )["review_case"]
        projection = project_review_case(narrowed)
        self.assertEqual([row["action_id"] for row in projection["unresolved_decisions"]], [defer_id])
        with self.assertRaisesRegex(ContractError, "unresolved_review_decision"):
            append_review_action(
                narrowed,
                self._teaching_command(narrowed, scope=kansai),
                idempotency_key="uncited-blocker-accept",
                occurred_at="2026-07-15T12:05:00Z",
            )

    def test_origin_and_retraction_actor_history_cannot_be_role_switched(self):
        with self.assertRaisesRegex(ContractError, "origin_action_forbidden"):
            append_review_action(
                self.case,
                _command("defer", _actor("actor:origin", "reviewer"), _scope(), None),
                idempotency_key="origin-defer",
                occurred_at="2026-07-15T12:01:00Z",
            )
        with self.assertRaisesRegex(ContractError, "retraction_actor"):
            append_review_action(
                self.case,
                _command("retract", _actor("actor:moderator", "moderator"), _scope(), None),
                idempotency_key="moderator-retract",
                occurred_at="2026-07-15T12:01:00Z",
            )

    def test_teaching_acceptance_requires_committed_claim_community_scope_and_rights(self):
        expert = self._append(
            self.case, "attest", _actor("actor:expert", "domain_expert"), _scope(),
            "expert-only", facet="expert_reviewed",
        )["review_case"]
        with self.assertRaisesRegex(ContractError, "community_attestation_required"):
            append_review_action(
                expert,
                self._teaching_command(expert),
                idempotency_key="expert-only-accept",
                occurred_at="2026-07-15T12:02:00Z",
            )

        attested = self._community_attested()
        with self.assertRaisesRegex(ContractError, "teaching_evidence"):
            append_review_action(
                attested,
                self._teaching_command(attested, evidence=["evidence:pedagogy-review"]),
                idempotency_key="no-rights-accept",
                occurred_at="2026-07-15T12:02:00Z",
            )

        uncommitted_target = copy.deepcopy(self.case["target"])
        uncommitted_target["commit_status"] = "draft"
        uncommitted = open_review_case(
            uncommitted_target, opened_by="actor:case-steward", opened_at="2026-07-15T12:00:00Z"
        )
        uncommitted = self._community_attested(uncommitted, actor_id="actor:draft-community")
        with self.assertRaisesRegex(ContractError, "uncommitted_claim"):
            append_review_action(
                uncommitted,
                self._teaching_command(uncommitted),
                idempotency_key="draft-accept",
                occurred_at="2026-07-15T12:02:00Z",
            )

        unscoped_claim = _claim(number=7)
        unscoped_claim["scope"] = _scope()
        unscoped_claim["scope"]["languages"] = []
        unscoped_claim["scope"]["communities"] = []
        unscoped_claim["validation_facets"][0]["scope"] = copy.deepcopy(unscoped_claim["scope"])
        normalized = validate_claim(unscoped_claim)
        unscoped = open_review_case(
            _target_from_claim(normalized), opened_by="actor:case-steward", opened_at="2026-07-15T12:00:00Z"
        )
        unscoped = self._append(
            unscoped,
            "attest",
            _actor("actor:unscoped-community", "community_reviewer", authority_scope=normalized["scope"]),
            normalized["scope"],
            "unscoped-attest",
            facet="community_attested",
        )["review_case"]
        with self.assertRaisesRegex(ContractError, "concrete_teaching_scope"):
            append_review_action(
                unscoped,
                self._teaching_command(unscoped, scope=normalized["scope"]),
                idempotency_key="unscoped-accept",
                occurred_at="2026-07-15T12:02:00Z",
            )

    def test_post_acceptance_challenge_suspends_teaching_but_retains_acceptance_history(self):
        attested = self._community_attested()
        accepted = append_review_action(
            attested,
            self._teaching_command(attested),
            idempotency_key="active-accept",
            occurred_at="2026-07-15T12:02:00Z",
        )["review_case"]
        self.assertTrue(project_review_case(accepted)["teaching_accepted"])
        challenged = self._append(
            accepted,
            "challenge",
            _actor("actor:post-accept-challenger"),
            _scope(),
            "post-accept-challenge",
            dissent={
                "statement": "New counterevidence suspends the teaching view.",
                "competing_claim_ids": ["hapa://hapa.language/claim/00000000-0000-4000-8000-000000000002"],
            },
            evidence=["evidence:new-counterexample"],
            needed=["Independent reassessment"],
        )["review_case"]
        projection = project_review_case(challenged)
        self.assertFalse(projection["teaching_accepted"])
        self.assertEqual(projection["status"], "accepted_for_teaching_suspended")
        self.assertIn("accepted_for_teaching", {row["facet"] for row in projection["validation_facets"]})
        self.assertEqual(projection["teaching_acceptance_scopes"][0]["suspended_by_action_ids"], [challenged["actions"][-1]["action_id"]])

        view = build_curated_view(
            card_id="C01",
            claims=[self.claim],
            review_cases=[challenged],
            scope=_scope(),
            curator=_actor("actor:curator", "curator"),
            labels=[{"language": "ja", "text": "Suspended teaching view"}],
            generated_at="2026-07-15T12:04:00Z",
        )
        self.assertFalse(view["claim_entries"][0]["teaching_accepted"])
        self.assertEqual(view["claim_entries"][0]["status"], "accepted_for_teaching_suspended")
        self.assertEqual(view["dissent_claim_ids"], [self.claim["identity"]["global_id"]])

    def test_projection_validation_visits_each_action_once(self):
        case = self.case
        for index in range(80):
            case = self._append(
                case,
                "defer",
                _actor("actor:steward-%d" % (index % 3), "reviewer"),
                _scope(),
                "linear-%03d" % index,
            )["review_case"]
        with mock.patch.object(governance, "_persisted_action", wraps=governance._persisted_action) as visited:
            result = project_review_case(case)
        self.assertEqual(len(result["action_ids"]), 80)
        self.assertEqual(visited.call_count, 80)


class GovernanceC01OverlayTests(unittest.TestCase):
    def test_two_real_c01_claims_remain_visible_with_scoped_dissent_and_no_base_mutation(self):
        payload = json.loads((ROOT / "data" / "claims" / "c01.json").read_text(encoding="utf-8"))
        claims = [validate_claim(value) for value in payload["claims"]]
        before = copy.deepcopy(claims)
        cases = []
        first_id = claims[0]["identity"]["global_id"]
        second_id = claims[1]["identity"]["global_id"]
        for claim in claims:
            cases.append(open_review_case(
                _target_from_claim(claim),
                opened_by="actor:c01-steward",
                opened_at="2026-07-15T13:00:00Z",
            ))
        cases[0] = append_review_action(
            cases[0],
            _command(
                "attest",
                _actor(
                    "actor:c01-literature-reviewer", "domain_expert",
                    authority_scope=claims[0]["scope"],
                ),
                claims[0]["scope"],
                None,
                facet="expert_reviewed",
                evidence=["source:c01-review-overlay"],
            ),
            idempotency_key="c01-claim-1-attest",
            occurred_at="2026-07-15T13:01:00Z",
        )["review_case"]
        cases[1] = append_review_action(
            cases[1],
            _command(
                "challenge",
                _actor(
                    "actor:c01-community-reviewer", "community_reviewer",
                    authority_scope=claims[1]["scope"],
                ),
                claims[1]["scope"],
                None,
                dissent={
                    "statement": "The interaction analysis and deictic-core account remain competing scoped explanations.",
                    "competing_claim_ids": [first_id],
                },
                needed=["Contemporary interaction corpus", "Multiple situated Japanese reviewers"],
                evidence=["source:c01-review-overlay"],
            ),
            idempotency_key="c01-claim-2-challenge",
            occurred_at="2026-07-15T13:02:00Z",
        )["review_case"]

        view = build_curated_view(
            card_id="C01",
            claims=claims,
            review_cases=cases,
            scope=claims[0]["scope"],
            curator=_actor("actor:local-curator", "curator", authority_scope=claims[0]["scope"]),
            labels=[{"language": "ja", "text": "C01 competing accounts"}],
            generated_at="2026-07-15T13:03:00Z",
        )
        self.assertEqual(set(view["included_claim_ids"]), {first_id, second_id})
        self.assertEqual(set(view["dissent_claim_ids"]), {first_id, second_id})
        self.assertEqual(view["excluded_claims"], [])
        self.assertEqual(claims, before)
        self.assertTrue(all(not row["teaching_accepted"] for row in view["claim_entries"]))
        self.assertTrue(all(row["authority_status"] == "declared_not_verified" for row in view["claim_entries"]))
        self.assertEqual(view["view_authority"], "local_curated_projection_not_consensus")
        self.assertEqual(view["privacy_class"], "local_private")
        self.assertEqual(view["export_class"], "never")


class MutationLockTests(unittest.TestCase):
    def test_two_spawned_processes_serialize_one_read_modify_write_region(self):
        context = multiprocessing.get_context("spawn")
        with tempfile.TemporaryDirectory() as directory:
            lock_path = str(Path(directory) / "mutations.lock")
            counter_path = str(Path(directory) / "counter.txt")
            Path(counter_path).write_text("0", encoding="utf-8")
            queue = context.Queue()
            processes = [
                context.Process(target=_locked_increment, args=(lock_path, counter_path, queue))
                for _ in range(2)
            ]
            for process in processes:
                process.start()
            for process in processes:
                process.join(5)
                self.assertEqual(process.exitcode, 0)
            self.assertEqual(sorted(queue.get(timeout=1) for _ in processes), ["ok", "ok"])
            self.assertEqual(Path(counter_path).read_text(encoding="utf-8"), "2")
            self.assertEqual(Path(lock_path).stat().st_mode & 0o777, 0o600)

    def test_contended_process_gets_bounded_machine_distinct_timeout(self):
        context = multiprocessing.get_context("spawn")
        with tempfile.TemporaryDirectory() as directory:
            lock_path = str(Path(directory) / "mutations.lock")
            queue = context.Queue()
            with CrossProcessMutationLock(lock_path, timeout_seconds=1):
                process = context.Process(target=_contended_lock, args=(lock_path, queue))
                process.start()
                process.join(5)
            self.assertEqual(process.exitcode, 0)
            self.assertEqual(queue.get(timeout=1), "timeout")


class GovernanceSchemaTests(unittest.TestCase):
    def test_new_governance_schemas_are_strict_draft_2020_12_documents(self):
        for name in ("review-action.schema.json", "review-case.schema.json", "curated-view.schema.json"):
            schema = json.loads((ROOT / "schemas" / name).read_text(encoding="utf-8"))
            self.assertEqual(schema["$schema"], "https://json-schema.org/draft/2020-12/schema")
            self.assertFalse(schema["additionalProperties"], name)
            self.assertTrue(schema["required"], name)
        action = json.loads((ROOT / "schemas" / "review-action.schema.json").read_text(encoding="utf-8"))
        self.assertEqual(set(action["properties"]["action"]["enum"]), set(REVIEW_ACTIONS))
        self.assertEqual(action["$defs"]["authority"]["properties"]["status"]["const"], "declared_not_verified")
        self.assertEqual(set(action["$defs"]["authority"]["required"]), {"status", "review_domain", "scope"})
        self.assertEqual(
            set(action["$defs"]["authority"]["properties"]["scope"]["$ref"].split("/")[-1:]),
            {"scope"},
        )
        for field in ("needed_evidence", "resolves_action_ids"):
            self.assertIn(field, action["required"])
        case = json.loads((ROOT / "schemas" / "review-case.schema.json").read_text(encoding="utf-8"))
        view = json.loads((ROOT / "schemas" / "curated-view.schema.json").read_text(encoding="utf-8"))
        self.assertEqual(case["properties"]["privacy_class"]["const"], "local_private")
        self.assertEqual(view["properties"]["privacy_class"]["const"], "local_private")
        self.assertIn("commit_status", case["$defs"]["target"]["required"])
        entry_required = set(view["properties"]["claim_entries"]["items"]["required"])
        self.assertTrue({"unresolved_decisions", "resolved_decisions", "teaching_acceptance_scopes"}.issubset(entry_required))
        rendered = json.dumps(action, sort_keys=True)
        for role in ("community_reviewer", "domain_expert", "corpus_reviewer", "teaching_curator"):
            self.assertIn(role, rendered)
        self.assertNotIn("private_local", json.dumps({"case": case, "view": view, "action": action}))

    def test_generated_contracts_have_exact_schema_field_sets(self):
        claim = validate_claim(_claim(number=20))
        case = open_review_case(
            _target_from_claim(claim), opened_by="actor:schema-steward", opened_at="2026-07-15T14:00:00Z"
        )
        action_result = append_review_action(
            case,
            _command(
                "attest", _actor("actor:schema-expert", "domain_expert"), _scope(), None,
                facet="expert_reviewed", evidence=["evidence:schema-check"],
            ),
            idempotency_key="schema-action",
            occurred_at="2026-07-15T14:01:00Z",
        )
        view = build_curated_view(
            card_id="C01",
            claims=[claim],
            review_cases=[action_result["review_case"]],
            scope=_scope(),
            curator=_actor("actor:schema-curator", "curator"),
            labels=[{"language": "ja", "text": "Schema fixture"}],
            generated_at="2026-07-15T14:02:00Z",
        )
        action_schema = json.loads((ROOT / "schemas" / "review-action.schema.json").read_text(encoding="utf-8"))
        case_schema = json.loads((ROOT / "schemas" / "review-case.schema.json").read_text(encoding="utf-8"))
        view_schema = json.loads((ROOT / "schemas" / "curated-view.schema.json").read_text(encoding="utf-8"))
        self.assertEqual(set(action_result["action"]), set(action_schema["required"]))
        self.assertEqual(set(action_result["review_case"]), set(case_schema["required"]))
        self.assertEqual(set(view), set(view_schema["required"]))
        self.assertEqual(
            set(view["claim_entries"][0]),
            set(view_schema["properties"]["claim_entries"]["items"]["required"]),
        )


if __name__ == "__main__":
    unittest.main()
