# Deterministic Today recommendations

Status: implemented Prototype 0.1 contract  
Policy: `hapa.language.recommendation-policy.v1`  
Request: `hapa.language.recommendation-request.v1`  
Projection: `hapa.language.recommendation-projection.v1`

## Purpose and truth boundary

The Today mission is a deterministic curriculum preview. It is not a mastery
claim, teaching-effectiveness claim, popularity signal, or stored learning
decision. The core receives an explicit canonical UTC `as_of`, committed Card
content, the learner's current private projections, and optional weights. It
does not read the clock, mutate either event ledger, or call a model.

Every result says `computed_not_stored`, `dry_run: true`,
`live_history_unchanged: true`, and `persistence: none_preview_only`. The
curriculum truth label is `candidate_curriculum_judgment`; all ten bundled Cards
remain candidate content not accepted for teaching.

## Request contract

Requests contain exactly these fields:

```json
{
  "schema_version": "hapa.language.recommendation-request.v1",
  "learner_id": "learner:local",
  "as_of": "2026-07-15T12:00:00Z",
  "limit": 3,
  "weights": {},
  "dry_run": true
}
```

- `as_of` is required, canonical UTC, and is the only time boundary.
- `limit` is an integer from 1 through 10.
- `weights` may contain only the twelve policy names. Each finite value is from
  0 through 2 with at most four decimal places; omitted factors default to 1.
  At least one effective weight must remain non-zero.
- Unknown, missing, duplicate, non-finite, or mistyped fields fail closed.
- The saved profile must be complete and match `learner_id` exactly.

## Obligation-first ordering

The service computes three fixed levels per Card before growth utility:

| Lane | Meaning | Level summary |
|---|---|---|
| `R` review | An unsatisfied delayed-review handoff | 3 due now/past; 2 within 24 hours; 1 within 7 days; otherwise 0 |
| `M` misconception | An unresolved coded form/concept error or current supported interference | 3 repeated/high-social-risk concept error; 2 concept, repeated form, or interference; 1 form; otherwise 0 |
| `E` evidence gap | Required dimensions still lack exact supported observed evidence | 2 after practice/completion; 1 during an active lesson or high uncertainty; otherwise 0 |

`T` is `max(R, M, E)`. A weight cannot change any obligation level. Candidate
rows are sorted lexicographically by:

1. higher `T`;
2. more obligation components tied at `T`;
3. higher `R + M + E`;
4. presence and time of the earliest unsatisfied review due date;
5. more unresolved coded-error occurrences, capped at two for ordering;
6. more required-dimension gaps;
7. higher weighted growth numerator;
8. candidate code ascending.

The action follows the highest fixed lane in `R`, then `M`, then `E` order on a
tie; otherwise it is a growth mission. Thus an active obligation always stays
ahead of an obligation-free Card, including after any slider change.

## Twelve transparent growth factors

The factors remain separate and in this exact order:

1. `functional_communicative_leverage`
2. `compositional_leverage`
3. `conceptual_divergence`
4. `transfer_risk`
5. `social_misunderstanding_risk`
6. `cultural_perspective_gain`
7. `emotional_leverage`
8. `personal_relevance`
9. `evidence_confidence`
10. `retention_gain`
11. `bridge_strength`
12. `interaction_cost`

Each factor exposes its value, uncertainty interval, effective value, weight,
integer contribution, authored/observed basis, provenance, review status, truth
status, and evidence debt. Interaction cost is inverted before contribution;
lower cost therefore increases growth utility. If a dynamic measure is unknown,
it uses value `0.5`, uncertainty `1.0`, interval `[0.0, 1.0]`, and evidence debt
`full_uncertainty_unknown`. Unknown never becomes zero, confidence, or a hidden
penalty.

Values and weights are converted to integer basis points with decimal
round-half-up. Contributions and sorting use integers. Floating-point utility
is only a bounded display projection and never the rank key.

Transfer risk may reflect the maximum of the authored prior, current unresolved
misconception level, and current supported interference. Personal relevance is
selected only from supported saved goals. Retention gain is one minus the latest
same-Card observed retention; bridge strength uses a current, nonterminal,
supported known-language relation coefficient times hypothesis confidence.
Interaction cost is the mean of bounded lesson-duration cost and authored
difficulty cost.

## Plural known-language bridges

Known languages are an unordered, case-insensitively unique profile set. A
bridge appears only for an exact profile label match and a current supported
relation. Every matching bridge is returned in deterministic order; the system
does not choose a primary language, designated source, or English pivot.

Bridge explanations disclose language, pattern, relation, confidence,
learner-position status, evidence/counterevidence counts, scoped text where
available, and truth status. Raw hypothesis, evidence, and counterevidence
identifiers are not retained by the browser.

## Catalog closure and digests

`data/recommendations/index.json` must name exactly one safe profile document
for each catalog Card and no unindexed profile document. Every profile must bind
the exact candidate code, global Card identity, and Card version. Its authored
Claim and source references must equal the normalized Card graph closure:

- Card graph Claim references equal the validated Claim set;
- Claim identifiers are unique and Claim-set `card_code` is exact;
- global identities are case-insensitively unique across Cards, Claims, and
  Sources, and every Card code/global/native alias is collision-free in both
  directions;
- Card graph source/evidence references equal the facet-source closure;
- source registry keys equal their embedded source identities;
- profile evidence references equal that same closed set;
- form/concept error taxonomy is globally consistent across every bounded
  active practice and canonical lesson-trace row supplied to one preview.

The content projection binds normalized Card, Claim-set, and per-source digests.
The output also carries:

- `policy_digest`: the complete disclosed policy;
- `snapshot_digest`: the exact private learner snapshot supplied by the service;
- `projection_digest`: the complete canonical preview before the digest field.

Missing, extra, scalar, duplicate, unsafe, legacy-shaped, future-dated, identity-
drifting, or unsupported history/content rows produce stable contract errors;
they are not skipped or silently coerced.

## Privacy and excluded inputs

Ranking may consume the learner's local profile, bounded practice/lesson
projections, and current revisable transfer hypotheses. It does not expose raw
attempts, transcripts, recordings, private notes, or evidence payloads.
Authenticated local API/CLI rows may carry bounded hypothesis/evidence trace
identifiers; the browser intentionally drops those identifiers. Withdrawn or
rejected evidence does not remain current.

The policy explicitly excludes clicks, dwell time, impressions, streaks, XP or
credit, activity volume, corpus/source/media counts, graph degree, population or
market size, language/Card popularity, aggregate cohort size or means, lesson-
revision source count, and model output. Display-only lesson selection never
changes rank.

## Surface behavior

- API: `GET /v1/recommendations/policy` and
  `POST /v1/recommendations/preview`.
- CLI: `recommendation policy` and `recommendation preview`.
- Browser: the resident Why-this-next panel shows `R/M/E/T`, all twelve factor
  controls, bridge context, lesson-selection disclosure, `as_of`, and digests.

The browser allowlists response fields, preserves server order, and never falls
back to the first library Card. A slider sends a debounced exact preview request;
there is no browser scoring or sorting function and no local/session storage.
The active slider keeps focus after the returned panel is rendered. Review-due
actions navigate to the Character Sheet; Atlas inspection does not silently
replace the current mission.

## Verification gates

Release proof covers golden deterministic ordering, weight precision, neutral
unknowns, interaction-cost inversion, known-language pluralism, catalog closure,
hash sensitivity, time boundaries, strict history validation, private-canary
non-disclosure, service/API/CLI byte equivalence, nonmutation, browser ordering,
focus, responsive layout, reduced motion, forced colors, and an urgent-obligation
visual invariant.
