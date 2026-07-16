# Opportunity Evaluation and Curator Registry

Status: implemented engineering contracts; production human evidence is not yet
available. These contracts close the software work for the M8 benchmark,
calibration, value, ranking, and registry Cards without claiming that the six
language pairs have been linguistically validated.

## Truth and authority boundary

WikiDict topology can seed an opportunity. It cannot establish sense identity,
lexical absence, bilingual acceptance, teaching acceptance, or community
authority. Every API in `hapa_language.opportunity_evaluation` returns a
candidate, engineering report, or private review projection. Every curator
event in `hapa_language.opportunity_registry` is `local_private`, has export
class `never`, records no publication side effect, and leaves
`accepted_for_teaching` false.

Scientific gap confidence and pedagogical value are different quantities:

- calibration estimates how well a method's confidence corresponds to held-out
  adjudicated labels for one directed pair and domain;
- value estimates the inspectable learning utility of reviewing a candidate;
- confidence is carried in a score receipt for review and is never a weighted
  value component;
- neither quantity can create a Card, accept a claim, or publish.

## Blinded benchmark protocol

`benchmark_protocol(rows)` accepts closed annotation packets. A packet includes
the directed pair, domain, one of the required control classes, a sense
definition, source and target contexts, evidence IDs, reviewer judgments, and
an adjudicated realization. System scores must be hidden.

A sample enters classifier truth metrics only when its status is
`human_adjudicated_gold`, it has at least two distinct bilingual reviewer IDs,
and its adjudicator is distinct from both reviewers. `synthetic_fixture` and
`human_review_pending` packets remain in the stratified manifest but never enter
gold metrics. The report records all 30 directed-pair coverage, domain/control
coverage, the manifest digest, confusion/F1/accuracy, and one of:

- `protocol_complete`: every directed pair has the configured minimum human
  gold count and every required control is represented;
- `human_evidence_incomplete`: safe software operation continues, but missing
  human evidence cannot be relabeled as gold and calibration stays disabled.

Required controls are exact translation, lexicalized MWE, productive grammar,
named entity, resource gap, and known uncertainty. Production sampling must
also intentionally cover domains; the implementation exposes counts rather
than inventing a universal domain list.

## Pair/domain confidence evaluation

`evaluate_held_out_confidence(rows, top_k=10)` consumes only blinded,
two-reviewer, `human_adjudicated_gold`, held-out labels. It reports by directed
pair and domain:

- precision@K and an integer 95% Wilson interval;
- recall on known positive cases and PR-AUC;
- Brier score and ten-bin expected calibration error;
- the same metrics for missing-edge and token/length baselines;
- method version, label-set version, snapshot IDs, item IDs, input-manifest
  digest, and mixed-version drift status;
- a pair/domain monotonic calibrator only after 50 held-out cases, both outcomes,
  and the documented 8000-basis-point precision@K gate.

Calibration uses integer basis points, exact rational isotonic comparisons, and
stable item-ID ties. It never borrows across a pair or domain. When a group is
missing or fails a gate, `apply_pair_domain_calibration(...)` returns the raw
value with `pair_domain_uncalibrated`, `review_required: true`, and no automatic
promotion. Model and embedding confidence remains a rank feature and not a
truth judge or learning-value factor.

The older `calibrate_confidence` and `apply_pair_calibration` functions remain a
pair-only low-level receipt for compatibility. New evaluation and release work
should use the held-out pair/domain APIs.

## Inspectable value policy

`value_policy()` freezes integer weights, bounds, missing-evidence behavior,
tie-breaking, quotas, and claim boundaries under a content digest.
`score_opportunity(value)` requires every nonzero component to bind at least one
evidence ID. The positive vector exposes:

- functional and compositional leverage;
- conceptual divergence and information loss;
- learner confusion and learner relevance;
- cultural explanatory value and emotional value;
- cross-pair reuse, usage dispersion, and domain breadth;
- evidence quality, novelty, Card readiness, and register/currency.

Uncertainty and review cost are explicit penalties. Hidden LLM scores, hidden
popularity scores, and confidence-as-value are excluded by policy. Missing,
unknown, floating, out-of-range, or unsupported factors fail closed.

Before ranking, the score receipt checks provenance, rights, integrity,
resource completeness, duplicate/supersession lineage, and blocking
counterevidence. Every exclusion carries reason codes. Resource gaps route to
data repair. Duplicate and superseded candidates remain visible in lineage and
private triage but cannot rank.

## Deterministic ranking and triage

`rank_opportunities(scores, limit=...)` rederives every score, rejects duplicate
stable IDs, normalizes raw value 60%, within-pair percentile 20%, and
within-domain percentile 20%, then applies pair, source-language,
target-language, and domain ceilings. A ceiling relaxes only after no remaining
candidate can satisfy the current caps; every selected row records its exact
relaxation level.

The receipt includes all source scores, hard-gate exclusions, Pareto-frontier
membership, the delta from the previous candidate, the margin to the next
candidate, uncertainty, component evidence, and deterministic tie rules.
`validate_ranking_receipt` rebuilds the complete ranking; changing a row and
computing a new outer hash is insufficient. `triage_ranking` remains a derived
projection and records no curator decision. It routes eligible and excluded
candidates to evidence, calibration, bilingual review, adjudication, data
repair, supersession, or Card-candidate review queues. “Card candidate ready”
is not a Card and is not teaching acceptance.

## Append-only curator decisions

`OpportunityDecisionRegistry(storage, corpus)` uses two existing stores with
different roles:

1. `Storage` private events are the append-only authority. Each opportunity has
   its own hash-chained feed. The event ID binds the opportunity and idempotency
   key. The payload binds action, reason, evidence, actor, expected version,
   custody, and the deterministic current-state projection.
2. `CorpusStore.put_triage_input` is the disposable current projection. It uses
   contiguous versions and compare-and-set. `opportunity_current` is rebuilt
   after a successful projection.

The action contract is the packaged
`schemas/opportunity-triage.schema.json`: `needs_evidence`, `shortlist`, `defer`,
`reject`, `route_data_repair`, `mark_card_candidate`, or `supersede`. Shortlist
and Card-candidate actions require evidence. All actions require an actor,
reason, evidence array, expected version, idempotency key, and UTC time.

Important behaviors:

- an exact retry reuses the immutable event and completes a missing Corpus
  projection;
- a reused idempotency key with different content fails;
- a stale, skipped, or conflicting version fails instead of overwriting;
- a rescan of the stable opportunity cannot erase decision history;
- `history()` returns the verified action sequence;
- `rebuild_projection()` verifies the private chain, rebuilds Storage views,
  and catches Corpus up using compare-and-set;
- `audit()` compares event re-derivation, Storage projection, and Corpus current
  state; event tamper, derived-view tamper, and projection divergence are
  reported;
- a corrupted Corpus current state is not silently overwritten. It requires an
  explicit repair decision after audit.

## Acceptance trace

| Work Card | Implemented evidence | Evidence-dependent state |
| --- | --- | --- |
| `hlang-gap-benchmark-protocol` | closed blinded packets, independent judgments/adjudication, controls, manifest, classifier report | no production 30-pair human-gold set; report remains `human_evidence_incomplete` |
| `hlang-gap-confidence-calibration` | held-out pair/domain metrics, baselines, integer interval/calibrator, threshold and drift receipts | groups without 50 qualified labels remain uncalibrated |
| `hlang-opportunity-value-policy` | evidence-bound integer factor vector, explicit penalties/exclusions, confidence separation | weights are versioned policy hypotheses, not outcome-study proof |
| `hlang-opportunity-ranking-engine` | hard gates, dedupe lineage, normalization, four diversity quotas, Pareto/comparison/sensitivity traces, full re-derivation | production snapshot-drift and no-English-dominance audits require production candidates |
| `hlang-opportunity-registry-triage` | private event history, CAS/idempotency, crash retry, rescan, replay, tamper and divergence audit | curator actions remain local and are not community or teaching acceptance |

## Verification

Focused tests:

```sh
python3 -m unittest -v \
  tests.test_opportunity_evaluation \
  tests.test_opportunity_registry
```

The fixtures prove contract behavior and deterministic replay. They are labeled
fixtures and do not count as bilingual gold, production calibration, community
review, learning-effect evidence, or publication evidence.
