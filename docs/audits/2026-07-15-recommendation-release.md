# Recommendation release audit — 2026-07-15

Evidence classes: `verified_fixture`, `verified_runtime`  
Truth boundary: deterministic candidate-curriculum preview, not teaching proof

## Outcome

The recommendation feature passes its local release gate. One shared core now
serves service, API, CLI, and Today UI; fixed `R/M/E` obligations precede the
twelve-factor growth lane; requests are explicit-time, preview-only, and
non-storing; catalog/history drift fails closed; and browser order is the server
order.

## Automated proof

- Full repository suite on the final combined recommendation and conflict-lineage
  tree: **403 tests in 83.356 seconds — OK**.
- Focused recommendation suites after final UI regression coverage:
  **70 tests in 4.585 seconds — OK**.
- Recommendation dependency suites: **42 tests in 4.680 seconds — OK**.
- Static recommendation UI coverage: **8 tests — OK**.
- Canonical CLI smoke completed with recommendation policy and preview checks.
- Python compilation, JavaScript syntax, JSON parsing, and diff-whitespace gates
  are recorded in the handoff after final documentation validation.

Focused coverage includes obligation precedence, integer basis points and
round-half-up, weight precision, interaction-cost inversion, neutral/full-
uncertainty unknowns, stable tie-breaks, all exact known-language matches,
strict practice/lesson/trajectory time and shape checks, content/Claim/source
closure, digest sensitivity, private-canary exclusion, nonmutation, API/CLI/core
canonical parity, browser allowlisting, focus restoration, responsive layout,
reduced motion, and forced colors.

The final residual regressions explicitly cover:

1. canonical service-created unobserved mastery, complete core dimensions, and
   inert carry-forward beside earlier observed evidence;
2. parsed `as_of` lesson recency using only bounded trace/completion/start time,
   never a future `last_step_at`;
3. exact canonical lesson-trace fields, order, length, IDs, outcomes, skipped
   semantics, state cursor, and append-time UTC ordering;
4. complete transfer-hypothesis lineage validation followed by current-head
   reduction, including revised, terminal, missing-parent, and cross-scope cases;
5. case-insensitive global Card/Claim/Source identity uniqueness plus Card
   code/global/native alias collision checks in both directions;
6. global form/concept taxonomy consistency across bounded active practices,
   canonical lesson traces, learners, Cards, and trajectory events; and
7. stable contract errors for scalar, heterogeneous-key, and scalar-row content
   maps before sorting or field access;
8. trace replay at both append and terminal completion boundaries, rejecting
   forged dimensions, error summaries, contribution intent, or evidence status
   without writing an event or projection; and
9. canonical lesson timestamps with three-to-six fractional digits plus stable
   top-level type errors for every exported lesson-state function.

## Runtime and visual proof

An authenticated loopback browser session exercised the real service and
committed ten-Card catalog at 1440×1000 and 390×844.

- Baseline growth preview: `C07, C05, C04`, with `R0/M0/E0/T0`.
- Only `compositional_leverage` changed from 1 to 2: server order became
  `C05, C07, C04`; the active slider retained focus and the projection digest
  changed.
- After recording a normal private C01 coded misconception, C01 remained first
  with `M3/T3` even while that growth weight stayed at 2. The action was
  `resolve_coded_error`, demonstrating the fixed-obligation invariant.
- Preview status remained `computed, not stored`; live history changed only for
  the separately invoked practice mutation, never for previewing.
- No horizontal document/card overflow was present at either viewport.

QA capture names in the Codex output bundle:

- `recommendation-today-desktop-before.png`
- `recommendation-today-desktop-after-weight.png`
- `recommendation-today-urgent-invariant.png`
- `recommendation-why-this-next-desktop.png`
- `recommendation-today-mobile.png`
- `recommendation-why-this-next-mobile.png`
- `recommendation-factor-truth-mobile.png`

## Visual defects found and fixed

1. Hand & Deck Builder titles clipped at the desktop rail edge. Cards now have
   explicit zero/min/max sizing and overflow containment; titles wrap to a
   bounded two-line block. DOM measurements confirmed every title remained
   inside its card and every card had equal client/scroll width.
2. Essential evidence-debt text used ellipsis for Retention gain and Bridge
   strength. Factor truth readouts now wrap. Desktop and mobile measurements
   showed the complete phrase `Full Uncertainty Unknown`, with equal client and
   scroll heights and no horizontal overflow.

Both fixes have static regression assertions.

## Residual boundary

This proof verifies deterministic implementation behavior against committed
candidate fixtures and a real local runtime. It does not promote any Card or
Claim to accepted-for-teaching, prove learning effectiveness, designate a pivot
language, or turn a revisable transfer hypothesis into a personal fact.
