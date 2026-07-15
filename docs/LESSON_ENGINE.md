# Hapa Language lesson engine

Status: implemented prototype contract; candidate pedagogy, not evidence of learning effectiveness

The lesson engine is the shared domain transition used by the service, loopback
API, JSON CLI, and browser UI. It builds a deterministic three-to-ten-minute
plan from a validated Meaning Card, stores the learner trajectory locally in
the private event chain, and never promotes candidate content into accepted
teaching knowledge.

## Canonical scene-first sequence

Every new lesson has the same ordered stage identifiers. Card-specific
mechanics, graph references, languages, timing, contribution invitation, and
review policy are embedded in the stage plan.

| Order | Stage ID | Purpose | Expected evidence dimensions |
|---:|---|---|---|
| 1 | `scene_elicitation` | Establish the scene before any pivot language and elicit an initial model | recognition, interpretation, confidence |
| 2 | `transfer_detection` | Record conceptual transfer as a hypothesis, never as fact | interpretation, confidence |
| 3 | `contrast_construal` | Reveal the contrast space and construal | recognition, interpretation |
| 4 | `forms` | Connect relevant forms, constructions, and embodiment | recognition |
| 5 | `residual` | Preserve shared meaning and residual non-equivalence | interpretation |
| 6 | `production` | Test recognition and production in a novel context | recognition, production, interpretation, confidence |
| 7 | `teach_back` | Ask the learner to explain the distinction in any known language | production, interpretation, confidence |
| 8 | `contribution_invitation` | Offer a separate attributed candidate-proposal path | none required |
| 9 | `delayed_review_handoff` | Schedule delayed recall and transfer without claiming mastery | none required |

Stage timing is allocated deterministically from the Card's
`lesson.duration_minutes`, and the integer stage times always sum to the full
duration. A plan reports `english_required: false`, `pivot_language: null`, and
`response_language_policy: any_known_language_or_nonverbal`. Network, camera,
and microphone are not required; every stage can advance in the text,
keyboard, or nonverbal degraded mode.

The Card's original authoring sequence is retained as `source_sequence` for
provenance. Runtime ordering always uses the canonical nine-stage `sequence`.

## Evidence contract

Recognition, production, interpretation, and confidence are independent
dimensions. Each starts `unobserved`; the engine never fills a missing
dimension from another score and never renames observations as mastery.
`conceptual_interpretation` in source Card review policies maps explicitly to
runtime `interpretation`.

`POST /v1/lessons/step` and `hapa-language lesson step` accept an optional
bounded `observation` object:

```json
{
  "outcome": "observed",
  "dimensions": {
    "recognition": {
      "value": 0.65,
      "evidence_strength": 0.5,
      "source": "learner_action"
    },
    "confidence": {
      "value": 0.4,
      "evidence_strength": 0.3,
      "source": "self_report"
    }
  },
  "form_errors": ["case_marker"],
  "concept_errors": ["agency_transfer"],
  "response_language": "ja"
}
```

- `outcome` is `observed`, `skipped`, or `needs_retry`.
- Values and evidence strength are finite numbers from zero through one.
- Evidence source is `learner_action`, `self_report`,
  `facilitator_observation`, or `delayed_recall`.
- Form and concept errors are distinct, bounded lower-case codes. They are not
  free-text learner responses.
- `response_language` is a short language/nonverbal code. English is never
  required.
- `contribution_intent` is accepted only at `contribution_invitation` and is
  `declined`, `considering`, or `draft_requested`. It has no publication effect
  and does not create a contribution.
- Omitting the observation is valid for accessibility and compatibility. The
  stage records `skipped` and an evidence gap rather than fabricating evidence.

Unknown fields fail closed. Raw attempts, notes, transcripts, audio, video,
biometrics, and unrestricted learner text are not accepted by this contract.

## State and resumability

`POST /v1/lessons/start` appends version 1 and returns the ordinary private
receipt plus `lesson`. The lesson contains:

- identity, Card/version, target languages, candidate truth, and plan schema;
- duration, ordered `stages`, `sequence`, `step_index`, and
  `current_stage_id`;
- the four separate `dimensions` and distinct form/concept `error_summary`;
- a coded, append-only `stage_trace` with deterministic trace IDs;
- `privacy_class: private_learner`, `export_class: never`, and local custody;
- a delayed-review policy and explicit no-English/no-device requirements.

Read the exact saved projection at `GET /v1/lessons/{lesson_id}` or:

```sh
hapa-language lesson show --lesson-id 'lesson:…'
```

The result is `{ "ok": true, "lesson": {...}, "resume": {...} }`. `resume`
contains `expected_version`, `status`, `step_index`, `next_stage_id`,
`remaining_stage_ids`, `can_step`, `can_complete`, and `degraded_mode`. Clients
send `expected_version` on the next mutation. A stale version fails with
`stale_version`; an out-of-order named stage fails with
`lesson_step_mismatch`.

Each successful step appends one private event and increments the projection
version. A repeated operation/idempotency-key with the identical command
returns the original receipt and projection; reusing the key for another
command fails with `idempotency_conflict`.

Completion is allowed only after all nine stages are traversed. It appends
`completion_summary`, `completion_quality`, `review_due_at`, and
`delayed_review`. The quality is `completed_with_evidence` when all four
dimensions were observed, otherwise `completed_with_evidence_gaps` with the
missing dimensions named. Both states say `mastery_claimed: false`.

## Truth, custody, and contribution boundary

Lesson plan and projection truth remain:

- `truth_state: candidate_not_accepted_for_teaching`;
- `pedagogy_status: unvalidated_candidate_lesson`;
- `evidence_boundary: fixture_behavior_not_learning_effectiveness`.

Lesson events and projections live only in the private ledger with export
class `never`. JSON-LD knowledge export cannot include them. The public event
partition remains unchanged. A contribution invitation records only a bounded
private intent; creating an attributed candidate requires the separate
contribution command and independent review still cannot mark it accepted for
teaching.

## Adapter examples

API step:

```http
POST /v1/lessons/step
Authorization: Bearer <local authority>
Idempotency-Key: lesson-step-001
Content-Type: application/json

{
  "lesson_id": "lesson:…",
  "step": "scene_elicitation",
  "expected_version": 1,
  "observation": {"outcome": "skipped"}
}
```

JSON CLI step and safe dry-run:

```sh
hapa-language lesson step \
  --json '{"lesson_id":"lesson:…","step":"scene_elicitation","expected_version":1,"observation":{"outcome":"skipped"}}' \
  --idempotency-key lesson-step-001

hapa-language lesson step \
  --json '{"lesson_id":"lesson:…","step":"transfer_detection","expected_version":2}' \
  --dry-run
```

CLI dry-run executes the same service transition against temporary copied
ledgers, then returns only an allowlisted plan. It does not echo observations
or mutate live history.

## Stable lesson errors

| Code | HTTP status | Meaning |
|---|---:|---|
| `invalid_request` | 400 | Unknown field, unsafe ID, or invalid version/step type |
| `invalid_lesson_observation` | 400 | Observation is outside the bounded evidence contract |
| `lesson_not_found` | 404 | No private lesson projection exists for the ID |
| `lesson_exists` | 409 | A requested lesson ID is already in use |
| `stale_version` | 409 | Saved projection changed since the client read it |
| `lesson_step_mismatch` | 409 | Named stage is not the next canonical stage |
| `lesson_sequence_complete` | 409 | No stage remains to advance |
| `lesson_incomplete` | 409 | Completion was requested before all stages were traversed |
| `lesson_not_active` | 409 | Step or completion was requested after completion |
| `idempotency_conflict` | 409 | Operation/key was reused for a different command |

All adapter error messages are stable and safe; validation errors do not echo
the rejected learner value.

## Verification

Focused contracts live in `tests/test_lesson_engine.py`,
`tests/test_lesson_api.py`, and `tests/test_lesson_cli.py`. The canonical smoke
flow traverses all stages before completion. Run:

```sh
python3 -m unittest \
  tests.test_lesson_engine \
  tests.test_lesson_api \
  tests.test_lesson_cli \
  tests.test_smoke -v
```
