# Private practice evidence and learning credit

Status: implemented accountable evidence contract
Schema: `hapa.language.practice-evidence.v2`
Custody: private learner ledger, non-exportable by default

Practice is evidence about a learner-owned trajectory. It is not a click
counter, a public contribution, or proof of mastery. The web UI, loopback API,
and JSON CLI call the same `HapaLanguageService.practice` transition. Canonical
events are append-only; progress and the Character Sheet are rebuilt from those
events and their explicit reversal receipts.

## Accountable record

`POST /v1/practice` and `hapa-language practice --json ...` accept a strict
object. Unknown top-level or nested fields fail closed. A standalone attempt
requires a resolvable `card_id`. `lesson_id` is optional; when present, its Card
and learner must match the saved lesson. `expected_lesson_version` provides an
optimistic check against the lesson projection version.

```json
{
  "action": "record",
  "card_id": "C01",
  "learner_id": "learner:local",
  "stage": "novel_application",
  "attempt": {
    "cue_id": "lesson.final.application",
    "response_mode": "typed",
    "response_present": true,
    "intervention": {"kind": "none", "applied": false},
    "outcome": "successful"
  },
  "feedback": {
    "codes": ["feedback.coded"],
    "form_errors": ["form.word_order"],
    "concept_errors": ["concept.frame_selection"]
  },
  "mastery": {
    "recognition": {
      "value": 0.8,
      "evidence_strength": 0.8,
      "evidence_source": "learner_action",
      "uncertainty": 0.2,
      "source_stage": "novel_application",
      "observed": true,
      "mastery_claimed": false
    },
    "production": {
      "value": 0.7,
      "evidence_strength": 0.8,
      "evidence_source": "learner_action",
      "uncertainty": 0.2,
      "source_stage": "novel_application",
      "observed": true,
      "mastery_claimed": false
    },
    "conceptual_interpretation": {
      "value": 0.75,
      "evidence_strength": 0.7,
      "evidence_source": "learner_action",
      "uncertainty": 0.3,
      "source_stage": "novel_application",
      "observed": true,
      "mastery_claimed": false
    },
    "confidence": {
      "value": 0.6,
      "evidence_strength": 0.5,
      "evidence_source": "learner_action",
      "uncertainty": 0.5,
      "source_stage": "confidence",
      "observed": true,
      "mastery_claimed": false
    }
  },
  "private_evidence": {"raw_transcript": "stored locally, never returned"},
  "retention": {
    "policy": "local_until_deleted",
    "delete_after": null,
    "withdrawal_state": "active"
  }
}
```

The four core dimensions are always represented separately:
`recognition`, `production`, `conceptual_interpretation`, and `confidence`.
Optional supported dimensions include pronunciation, cultural nuance, gesture
observation/interpretation/imitation/context production, retention, and
teach-back. The lesson-player adapter alias `interpretation` is normalized to
`conceptual_interpretation`; it is not collapsed into production or
recognition.

An observed row has a finite `value`, positive bounded `evidence_strength`,
bounded `uncertainty`, and an explicit source. An unobserved row is canonicalized
as `value: null`, zero strength, source `unobserved`, and
`mastery_claimed: false`. Valid evidence sources are:

- `unobserved` and `self_report` (preserved but not credit-eligible);
- `learner_action`, `coded_lesson_observation`, `direct_observation`,
  `delayed_recall`, and `verified_retest`.

Form errors and conceptual framing errors remain separate coded arrays. Raw
answers do not belong in `attempt`, `feedback`, or error codes; raw local
material belongs only in `private_evidence` under its consent and retention
record.

Consent is recorded separately for contribution and aggregate research; neither
is implied by practicing. Active consent requires a bounded scope and decision
time, while revocation retains the earlier decision time and sets `allowed:
false`. Retention is either `local_until_deleted` or `delete_after` with an
explicit deadline. `session_only` is not accepted by this persisted endpoint
because claiming it while appending an event would be false. Withdrawal and
deletion states are explicit, and a `deleted` record cannot retain private
content.

## Complete trajectory

The Character Sheet preserves coverage across this ordered trajectory:

1. initial interpretation;
2. confidence;
3. attempt;
4. error or hesitation;
5. intervention;
6. revised interpretation;
7. novel application;
8. delayed recall;
9. spontaneous use.

Each attempt records one canonical stage. Progress reports observed and
unobserved stages instead of treating one successful interaction as a complete
trajectory.

## Evidence-derived learning credit

The server derives credit; clients cannot submit a delta. Credit is zero unless
all four core dimensions are observed from credit-eligible source attestations,
the evidence strength is positive, a coded response exists, and the outcome is
`partial` or `successful`. Skips, unobserved dimensions, self-report-only work,
duplicates, and invalid evidence receive an explicit `zero_credit` receipt.

For eligible evidence, the bounded learning delta is:

```text
mean(
  recognition value × strength,
  production value × strength,
  conceptual interpretation value × strength
) × 10 × outcome factor
```

The outcome factor is `1.0` for successful and `0.5` for partial. Confidence is
preserved and must be accountable, but it does not inflate the score. Learning,
teaching, and discovery remain separate ledgers. The practice path creates only
learning receipts. There are no rewards for opens, taps, page completion, or
other vanity activity.

The source enum is supplied by the local caller. It is not an authenticated
observer receipt and does not establish who observed the attempt. Every receipt
therefore states `basis: schema_validated_local_attestation`,
`independent_verification: false`, and `pedagogical_proof: false`. The internal
credit-ledger field `verified: true` means only that the attestation passed the
bounded contract and credit policy. It does not mean externally verified truth,
pedagogical validity, mastery, or cultural authority. A future independent
observer flow must carry its own authenticated actor/evidence receipt before it
may claim a stronger basis.

Every receipt includes its evidence IDs, status, delta, policy, reason codes,
and reversal eligibility. The same idempotency key and same command returns the
same receipt; a changed command under that key fails with
`idempotency_conflict`.

## Exact one-time reversal

Accepted learning credit can be reversed without deleting its evidence event:

```json
{
  "action": "reverse_credit",
  "reversal_of": "practice:...",
  "learner_id": "learner:local",
  "reason_code": "learner.withdrawal",
  "expected_credit_version": 1
}
```

`reversal_of` may name the practice ID or its credit event ID. The service
validates learner ownership, requires a positive accepted original, and appends
the exact inverse delta. A second reversal under another key is rejected. A
replay under the original reversal key is idempotent. Reversal never rewrites
the append-only evidence event.

## Character Sheet and redaction

`GET /v1/progress` and `hapa-language progress` derive:

- per-dimension and per-Card observation counts;
- evidence-weighted values, source sets, evidence IDs, and latest coded row;
- mean and range of uncertainty rather than a false certainty label;
- separate form and concept error counts;
- observed/unobserved trajectory stages;
- accepted, ignored, and reversed learning-credit receipts;
- `xp` as a compatibility label for the same evidence-derived reversible
  learning total, never a second reward system.

Stored `private_evidence`, consent scopes/timestamps, and other private
retention detail are omitted from progress, dry-run plans, errors, and JSON-LD
export. The
mutation response exposes only `evidence_custody:
private_learner_non_exportable`, bounded consent allowed/revoked status, and the
active retention policy/status; it omits consent scopes and other private
detail. A CLI `--dry-run` runs the exact transition on
temporary cloned ledgers and returns only allowlisted plan fields; live history
does not change.

## Stable safety failures

Adapters return stable safe codes without raw values or validation paths:

- `invalid_practice_evidence`: schema, range, coded evidence, or unknown-field
  failure;
- `practice_reference_mismatch`: Card or learner does not match the lesson;
- `stale_version`: optimistic lesson/credit version is no longer current;
- `idempotency_conflict`: one key was reused for a different command;
- `practice_credit_not_found` / `practice_credit_not_reversible`;
- `practice_credit_already_reversed`.

This model records accountable private local attestations. It does not certify
pedagogy, independent verification, language mastery, cultural authority, or
the truth of a candidate Card.

## Pre-v2 local history

Private practice projections created before v2 remain append-only local history;
the runtime does not rewrite or silently promote them. Progress counts them as
`legacy_uncredited_practice_events`, excludes their free-form mastery values
from the Character Sheet, and grants them no v2 learning credit. Every new
practice write uses v2. Migration requires a new accountable evidence event,
not relabeling old bytes.
