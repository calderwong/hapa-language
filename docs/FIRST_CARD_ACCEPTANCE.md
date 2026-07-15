# First Card end-to-end acceptance

Board card: `hlang-first-card-e2e`  
Acceptance Card: `C01`  
Runtime gate: engineering behavior verified  
Content truth: candidate, partial, and **not accepted for teaching**

This is the release contract for the first complete Hapa Language Card loop. It
certifies deterministic application behavior, visible evidence boundaries,
private custody, reviewed revision serving, and peer reconstruction. It does
not certify Japanese linguistic truth, community authority, learner mastery,
pedagogical effectiveness, or the superiority of a revised lesson.

## Decision

The engineering gate passes only when `tests/test_first_card_e2e.py`, the
golden C01 fixture suite, and the complete repository suite all pass on the same
working tree. C01 remains a partial candidate because licensed Japanese audio,
community review, corpus evidence for the exact contrasts, and learner-study
evidence are missing.

## Acceptance matrix

| Required outcome | Committed fixture truth | Runtime truth and visible result | Exact acceptance evidence |
|---|---|---|---|
| Open without a designated English source or pivot | C01 has target language `ja`; no Card label is designated `en`. Interface prose may be English, but it is not source content. | Lesson returns `pivot_language: null`, `english_required: false`, target `ja`, and accepts any known language or nonverbal response. | Full Card parity and lesson start in `test_first_card_matrix_and_private_loop_have_service_api_cli_browser_parity`. |
| Keep concept, sense, construction, pronunciation, gesture, and residual separately inspectable | Concept and residual have exact committed graph refs. C01 asserts no distinct sense, construction, or gesture object. Its availability record says licensed Japanese audio/video are missing. | Full Card detail returns `hapa.language.inspectable-card-dimensions.v1` with six ordered lanes. Absence remains `not_asserted`; pronunciation remains `unavailable_missing_licensed_media`; no placeholder signal, gesture, or linguistic content is invented. | Service/API/CLI equality plus the real browser normalization model in the first parity test. |
| Display scope, source, confidence, uncertainty, validation, provenance, and license | Two scoped candidate claims, two exact source refs, candidate facets, confidence basis/value/uncertainty, Card provenance, source license and permitted-use fields are committed. | Meaning Atlas renders scoped claims, evidence gaps, confidence/uncertainty, facets, source records, license, permitted use, and the six independent dimension lanes. | C01 detail assertions and served `/index.html` static-contract assertions. |
| Teach in under ten minutes | Card duration is six minutes. | Canonical nine-stage lesson returns `duration_minutes: 6` and 360 allocated seconds. | Cross-surface private lesson trace. |
| Elicit prior knowledge without turning transfer into fact | Card sequence includes `elicit_prior_model`. | Stage 2 is `transfer_detection` with purpose `elicit_prior_model_and_mark_transfer_as_hypothesis`. | Lesson-plan assertion and completed stage trace. |
| Keep mastery evidence and teach-back separate | Card has a separate `teach_back` step. Practice supports independent core dimensions and optional `teach_back`. | Lesson production and teach-back are distinct stages; the private practice receipt stores `production` and `teach_back` under different keys and never claims mastery. | Completed lesson plus private practice assertion. |
| Keep learner evidence in learner custody | Card policy is private-first; no public export is authorized. | Lesson and practice events are private append-only records with `export_class: never`; raw canaries do not appear in public events or JSON-LD export. | Private-loop test, restart check, and recursive public-payload scan. |
| Accept a proposal without changing teaching knowledge | Contribution is a separate candidate object. | Independent review can produce `reviewed_candidate`, while `accepted_for_teaching` remains false and canonical C01 detail is byte-equivalent before and after. | Contribution propose/review portion of the private-loop test. |
| Keep competing claims without inventing mutual opposition | C01 commits two distinct candidate analyses. Both `competes_with` arrays are empty, so the fixture does not claim that they are mutually exclusive. | Two explicit scoped lineage forks cite both exact C01 claims as evidence. Their heads coexist in an unsettled conflict; neither Card claim is mutated or silently chosen. | `test_two_scoped_lineage_forks_keep_c01_claim_evidence_in_conflict`. |
| Reopen offline while resident data remains available | Card content is committed locally; lesson history is in the local private ledger. | A fresh service with the same state root and replication disabled reopens exact C01 detail and the completed lesson. Replication truth is `unavailable`, not fabricated success. | Restart/offline portion of the private-loop test; browser offline state remains explicit. |
| Transfer signed history to a second peer through Hypercore | The bundle contains only the committed C01 Card, graph, claim set, exact source closure, and truth-labelled availability. | A real origin IdentitySidecar signs the event; a real Hypercore origin serves it; a distinct peer selectively downloads and verifies the feed; reconstruction accepts the exact event with no quarantine and retains both claims. | `test_signed_c01_history_reconstructs_on_a_second_real_hypercore_peer`. |
| Propose, review, select, and serve a later lesson using only consented cohort-safe aggregate evidence | No revised lesson exists in the content fixture. It is derived only from five active, separately consented private practice rows. | Aggregate v1 is minimized and signed; an independent reviewer accepts a bounded strategy; later learners receive `1.1.0-first-card`; source learners remain on `1.0.0`; only `production` carries the declared strategy; every truth label says not proven better and not linguistic/cultural truth. | `test_consented_aggregate_revision_is_selected_and_served_only_to_later_learners`. |

## Exact fixture-versus-runtime truth labels

The full Card detail exposes this ordered projection. These strings are wire
contract, not display decoration.

| Lane | Fixture label | Runtime status | Refs | Teaching label |
|---|---|---|---|---|
| `concept` | `committed_candidate_graph_refs` | `available` / `exact_ref_projection` | exact C01 focal contrast-set ref | `candidate_not_accepted_for_teaching` |
| `sense` | `no_committed_graph_object` | `not_asserted` | none | `candidate_not_accepted_for_teaching` |
| `construction` | `no_committed_graph_object` | `not_asserted` | none | `candidate_not_accepted_for_teaching` |
| `pronunciation` | `committed_availability_gap` | `unavailable_missing_licensed_media` | none | `candidate_not_accepted_for_teaching` |
| `gesture` | `no_committed_graph_object` | `not_asserted` | none | `candidate_not_accepted_for_teaching` |
| `residual` | `committed_candidate_graph_refs` | `available` / `exact_ref_projection` | exact C01 semantic-residual ref | `candidate_not_accepted_for_teaching` |

A reviewed lesson selection uses these exact boundaries:

- `adaptation_label: adapted_from_aggregate_evidence`;
- `later_learners_only: true`;
- `claim_class: teaching_effectiveness_candidate`;
- `proven_better: false`;
- `linguistic_truth: false`;
- `cultural_truth: false`;
- `source_cohort_excluded: true`.

The served target stage adds
`truth_state: reviewed_candidate_strategy_not_proven_better`. Non-target stages
have no `adaptation` member. A baseline or source-cohort lesson has
`adaptation_label: baseline`, null proposal/aggregate fields, and no adapted
stage.

## One canonical cross-surface trace

1. The application core opens complete C01 detail.
2. `GET /v1/cards/C01` and `hapa-language card C01` return the same canonical
   payload, including the six-lane projection.
3. The protected API starts a private six-minute, no-pivot lesson.
4. The JSON CLI appends the first bounded checkpoint.
5. The shared application core appends the middle checkpoints.
6. The protected API appends the final checkpoint.
7. The JSON CLI completes the lesson and schedules review.
8. A separate private practice record keeps core mastery dimensions and
   teach-back distinct; raw canary content remains non-exportable.
9. A contribution is proposed and independently reviewed as candidate-only;
   the Card payload remains unchanged.
10. A restart with peer runtime disabled reopens the same resident Card and
    lesson.
11. The production browser model consumes the exact dimension and lesson
    payloads. It shows served version, baseline, adaptation label, proposal,
    aggregate version, target-stage strategy, expected-effect code, and the
    not-proven-better boundary.
12. Five separately consented learner rows produce one minimized cohort-safe
    aggregate. A bounded revision is proposed, independently reviewed,
    selected, and actually served to a later learner. The same idempotency key
    returns the same lesson. A source learner remains on baseline. Restart
    preserves the selection result.
13. Two local lineage forks cite the exact two C01 claims and remain unsettled.
14. A signed C01 bundle is appended to a real Hypercore origin, selectively
    transferred to a distinct peer, feed-verified, and reconstructed with both
    claims and no quarantine.

## Surface parity

| Surface | Reads | Mutations / model proof |
|---|---|---|
| Application core | Full Card, lesson, aggregate, selection, lineage, offline restart | Middle lesson checkpoints, practice, contribution, aggregate/revision, lineage forks |
| Protected API | Full Card, lesson resume, explicit lesson selection | Lesson start/final checkpoint; revised later-learner start and idempotent replay |
| JSON CLI | Full Card and lesson show | First checkpoint, completion, source-learner baseline start |
| Browser model | Six independent dimension lanes | Exact served-version/adaptation/target-stage strategy normalization; static UI IDs and truth copy are served |
| Hypercore peer A → peer B | Origin declaration and signed bundle | Selective block transfer, feed verification, signature/trust verification, deterministic reconstruction |

## Runbook

Focused gate:

```text
python3 -m unittest tests.test_first_card_e2e -v
```

Golden C01 parity:

```text
python3 -m unittest tests.test_golden_fixtures -v
```

Complete release verification:

```text
python3 -m unittest discover -s tests -v
```

The frozen machine-readable report is
`docs/audits/2026-07-15-first-card-e2e.json`. Its hashes are evidence anchors
for the tested bytes, not signatures of cultural truth or teaching quality.
Report SHA-256:
`44ec7a2dcfe006acc773a2c98e9e1f039d50b9acd340c2c1bba99510067c5bbc`.

The report records a passing four-test first-Card gate, passing six-test golden
gate, and passing 23-test adjacent UI gate. Its same-tree complete run passed
all 494 tests in 97.537 seconds. Under the decision rule above, the frozen
engineering gate is green.

## Stop-ship conditions

- any lane disappears, merges with another lane, gains an uncommitted ref, or
  converts absence into content;
- English becomes a required source/pivot or a non-English/nonverbal path stops
  being complete;
- scope, source, confidence, uncertainty, validation, provenance, license, or
  evidence gaps disappear from full detail;
- a proposal or lineage action mutates committed teaching content;
- raw learner content or learner identity enters a public event or export;
- a source learner receives the revision derived from their cohort;
- a reviewed revision is selectable but not served, applies outside its target
  stages, or is described as proven better;
- offline reopen depends on fabricated peer availability;
- the second Hypercore peer cannot verify and reconstruct the exact signed C01
  bundle;
- any focused, golden, or full-suite check fails.
