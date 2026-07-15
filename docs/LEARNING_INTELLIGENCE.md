# Consented learning intelligence

Status: implemented protected API and JSON CLI workflow; browser controls are
not implemented.

Hapa Language can derive a minimized lesson-effectiveness candidate from
private practice evidence, use that candidate to propose a bounded teaching
change, require independent review, and select an accepted change for later
learners. This is adaptation evidence, not linguistic truth, cultural truth, or
proof that a lesson is better.

## Boundary and claim contract

The private input contract is only
`hapa.language.practice-evidence.v2`. Derivation selects the deterministic
latest qualifying practice event for each distinct learner and requires at
least five learners on the same global Card ID and lesson version. Every source
row must have all of the following:

- an active, separately stored `aggregate_research` consent record scoped to
  `lesson-effectiveness`;
- an active consent snapshot in that practice event, bound to the current
  consent epoch;
- active retention and no aggregate withdrawal/deletion overlay;
- private learner custody and `export_class: never`.

Consent is not operation authority. Each command also supplies this exact
authority object:

```json
{
  "authority": {
    "actor_id": "person-or-learner-id",
    "role": "researcher",
    "scopes": ["aggregate_research.derive"],
    "status": "declared_not_verified"
  }
}
```

The protected loopback bearer/session boundary authenticates local API access,
not the claimed person or role. The authority object records the actor's
declared role and exact operation scope; `status: declared_not_verified` is
mandatory and is preserved in state and safe results. It is not a credential,
role proof, or verified attestation.
Learner consent and withdrawal additionally require `actor_id` to equal the
affected learner ID. Supported scope/role pairs are:

| Operation scope | Allowed role |
|---|---|
| `aggregate_research.consent` | `learner` |
| `aggregate_research.derive` | `researcher` |
| `aggregate_research.withdraw` | `learner` |
| `lesson_revision.propose` | `teaching_author`, `researcher` |
| `lesson_revision.review` | `teaching_reviewer` |
| `lesson_revision.select` | `learner`, `teacher` |

The signed public event uses `privacy_class: aggregate_research` and
`export_class: consented_aggregate`. It contains cohort size, dimension means,
a digest of the source event set, sample-policy labels, and explicit teaching
claim labels. It never contains learner IDs, source event IDs, attempts,
feedback, transcripts, media, sensitive attributes, canaries, or private
evidence. Source learner/event IDs remain in a separate private control
projection so withdrawal and later-learner exclusion can be enforced without
crossing the boundary.

Public truth labels are deliberately narrow:

```json
{
  "claim_class": "teaching_effectiveness_candidate",
  "linguistic_truth": false,
  "cultural_truth": false,
  "proven_better": false,
  "adaptation_label": "adapted_from_aggregate_evidence"
}
```

The comparison is `descriptive_baseline_only_no_control_group`; uncertainty is
`not_estimated`. Delayed-transfer evidence is not yet available, so the
application never says “proven better.”

## Workflow

1. Each learner grants separate, versioned consent for one Card and lesson
   version. Revocation increments the consent epoch, so later re-consent never
   silently reauthorizes older practice.
2. Future practice records snapshot the active consent and its epoch. An
   embedded `allowed: true` value cannot bypass the separate record.
3. A researcher derives version 1 with `expected_version: 0`. A signed,
   minimized public event and a private source-control event are appended.
4. A teaching author proposes a candidate lesson version plus exactly one
   bounded change object: `teaching_strategy_code`, one or more canonical
   `target_stage_ids`, and `expected_effect_code`.
5. A different teaching reviewer accepts, requests revision, or rejects it.
   Self-approval fails closed. Acceptance never changes a Card's linguistic or
   cultural claims.
6. Selection preserves the baseline. A reviewed candidate is eligible only
   while its exact aggregate version remains current and only for learners who
   were not in its source cohort.

Every mutation requires an idempotency key and an expected version at the
relevant concurrency boundary. Same key/same request replays the receipt;
same key/different request and stale versions fail closed. Both ledgers rebuild
their projections deterministically from append-only events.

## Withdrawal and recalculation

A source learner may append a `withdrawn` or `deleted` overlay against the
current aggregate version. The source row is excluded before any new public
state is computed.

- If at least five eligible distinct learners remain, the service publishes a
  new signed aggregate version with newly computed means and source digest.
- If fewer than five remain, it publishes a minimized invalidation with no
  metrics or source details.
- Revisions tied to the replaced aggregate version receive a private
  `evidence_invalidated` history event and cannot be selected.
- A consent change or new practice makes current-source control fail closed;
  status reports `recalculation_required` and selection returns the baseline
  until a versioned recalculation is published.

This preserves withdrawal history and the original baseline while preventing a
stale candidate from continuing to adapt lessons.

## API and CLI

Protected routes are:

- `GET /v1/learning-intelligence`;
- `POST /v1/learning-intelligence/consent`;
- `POST /v1/learning-intelligence/aggregates/derive`;
- `POST /v1/learning-intelligence/aggregates/withdraw`;
- `POST /v1/learning-intelligence/lesson-revisions/propose`;
- `POST /v1/learning-intelligence/lesson-revisions/review`;
- `POST /v1/learning-intelligence/lesson-selection`.

The first five POST mutations accept `dry_run: true`; they then execute the
same service transition against copied ledgers and do not require an
idempotency key. Lesson selection is a non-stored protected read expressed as
POST because it carries scoped authority and learner context. Browser-session
POSTs require same-origin CSRF. Bearer callers remain origin checked.

The JSON CLI mirrors those operations:

```sh
hapa-language learning-intelligence status
hapa-language learning-intelligence consent --input consent.json --idempotency-key consent-001
hapa-language learning-intelligence derive --input derive.json --idempotency-key derive-001
hapa-language learning-intelligence withdraw --input withdrawal.json --idempotency-key withdraw-001
hapa-language learning-intelligence propose --input proposal.json --idempotency-key proposal-001
hapa-language learning-intelligence review --input review.json --idempotency-key review-001
hapa-language learning-intelligence select --input selection.json
```

Add `--dry-run` to a mutation to receive only an event delta and safe target
truth. The plan never returns learner or source identifiers.

The API and CLI are complete adapters over one service core. The browser UI is
reported as `unavailable_not_implemented`; no hidden or partially wired browser
control is claimed.

## Privacy, withdrawal, and adaptation test matrix

| Case | Expected result | Automated evidence |
|---|---|---|
| Four distinct learners | Derivation fails cohort safety | `test_consent_and_minimized_aggregate_privacy_matrix` |
| Embedded consent without separate record | Practice fails closed | `test_embedded_consent_cannot_bypass_separate_active_consent` |
| Five valid learners with raw canaries | Signed aggregate has no IDs, canaries, prohibited keys, attempts, or media | `test_consent_and_minimized_aggregate_privacy_matrix` |
| Six learners, one withdrawal | Version 2 recalculates to cohort five with a new source digest | `test_withdrawal_recalculates_six_to_five_without_identity_leak` |
| Five learners, one deletion | Metrics disappear; aggregate and dependent revision invalidate | `test_withdrawal_invalidates_small_cohort_revision_and_rebuilds` |
| Author attempts self-approval | Review fails separation of duties | `test_independent_review_baseline_and_later_learner_only` |
| Source-cohort learner requests selection | Baseline remains selected | `test_independent_review_baseline_and_later_learner_only` |
| New learner requests selection after independent acceptance | Candidate is labelled adapted, later-only, and not proven better | `test_independent_review_baseline_and_later_learner_only` |
| Private/public projection rebuild | Digests remain identical | `test_withdrawal_invalidates_small_cohort_revision_and_rebuilds` |
| API/CLI dry-run | Same safe plan; live ledgers unchanged | `test_shared_dry_run_and_cli_json_parity_leave_history_unchanged`, `test_api_is_protected_csrf_guarded_and_uses_same_dry_run` |
| API without authority or browser CSRF | Request is denied | `test_api_is_protected_csrf_guarded_and_uses_same_dry_run` |
