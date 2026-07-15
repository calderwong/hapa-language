# Concept portfolio and delayed review

Status: browser Character Sheet implemented over existing protected projections
Board card: `hlang-portfolio-review`
Custody: private learner projection, never a public contribution

## What the Character Sheet shows

The Character Sheet is an evidence portfolio, not a level screen. It reads the
same `GET /v1/progress` and `GET /v1/reviews` projections used by the JSON CLI.
The browser does not calculate a new credit event, write a mastery claim, or
create a review schedule.

The portfolio keeps these supported dimensions separate:

- recognition, production, conceptual interpretation, and confidence;
- pronunciation and cultural nuance;
- gesture observation, interpretation, imitation, and contextual production;
- retention and teach-back.

For each dimension the selected Card dossier shows the evidence-weighted value,
observation count, mean evidence strength, mean and range of uncertainty, and
the latest bounded source/stage when present. An unobserved dimension stays
explicitly unobserved with zero strength and full uncertainty. No value is
rendered as pedagogical proof or independently verified mastery.

## Per-language view without a pivot

Practice evidence is currently projected per Card, not per response language.
The browser joins each Card to its returned language scopes and offers one
portfolio view per scope. A multilingual Card therefore appears in every
language it touches. The UI says this directly: repeated placement is shared
Card scope, not evidence that one observation isolated ability in each
language.

No language is selected as a source, default pivot, or universal comparison
ground. `und` is labeled as an unspecified language scope rather than silently
renamed. The language selector only organizes the returned Card projection; it
does not mutate the learner profile.

## Evidence, zero credit, and reversals

`self_report` remains visible and is labeled as preserved with zero credit. A
schema-validated local attestation remains explicitly not independently
verified and not pedagogical proof. The footer displays the existing reversible
learning total, accepted and ignored receipts, exact reversal count, and
trajectory coverage. `xp` is not used as a second reward system or decorative
rank.

The browser projection uses an allowlist. It does not carry learner or lesson
IDs, evidence IDs, raw attempts, transcripts, recordings, private notes,
consent detail, or private retention settings into its render model.

## Last retention

The selected Card shows the latest coded `retention` row when one exists:
value, evidence strength, uncertainty, source, and trajectory stage. The
current progress projection does not expose an observation timestamp, so the
browser does not invent one. If there is only a scheduled review, the panel
says retention is still unobserved and shows the schedule as a future evidence
opportunity rather than retained ability.

## Why a review is due

Every queue item explains its returned truth in plain language:

1. the exact protected due time and whether it is due or scheduled;
2. that the completed lesson created the delayed-recall interval;
3. whether completion returned all four lesson observations or evidence gaps;
4. which lesson dimensions the review will revisit; and
5. that the review adds a new observation without rewriting the earlier record
   or claiming mastery.

An invalid or missing due time is labeled unavailable. Nothing is presented as
overdue without a parseable returned schedule. The browser performs no opaque
priority scoring and offers no engagement-derived recommendation.

## Interaction and accessibility

Desktop uses a contained three-lane console: language/Card list, resident
evidence dossier, and delayed-review queue. At intermediate widths the review
queue moves below while the selected source and dossier remain side by side.
On narrow screens the lanes stack; selecting a Card or review scrolls the
dossier into view, moves focus to its labeled region, and respects reduced
motion. The Card list supports Up/Down/Home/End navigation in addition to normal
Tab and button activation.

Written labels accompany hue and meters. Native select/buttons, polite status
regions, visible focus, 42-pixel controls, forced colors, reduced motion, and
styled bounded scroll regions are part of the release checks.

## Verification

`tests/test_portfolio_ui.py` covers the allowlisted projection, multilingual
scope behavior, evidence-strength and uncertainty math, latest retention,
self-report zero-credit truth, reversible credit, due explanations, keyboard
selection, responsive reveal, reduced motion, and forced colors. Static asset
and security tests confirm the Character Sheet ships inside the existing
same-origin browser bundle with no new adapter or credential surface.

Live audit evidence and exact test totals are recorded in the release audit at
`docs/audits/2026-07-15-character-sheet-portfolio-release.md`.
