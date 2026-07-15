# Hapa Design Audit — Evidence Review Studio (2026-07-15)

Auditor: Codex governance workbench · Standard: HAPA_DESIGN_SYSTEM.md v1.3

## Scope

Surface: the separate `#review` Evidence Review Studio, including the exact-version
queue, resident case dossier, governed action composer, and local plural curated
view. Entry files: `web/index.html`, `web/app.js`, and `web/styles.css`.

Live evidence:

- Desktop, 1440 × 1000:
  `/Users/calderwong/Documents/Codex/2026-07-14/re/outputs/governance-review-desktop.png`
- Mobile, 379 × 820:
  `/Users/calderwong/Documents/Codex/2026-07-14/re/outputs/governance-review-mobile.png`

The live capture uses a real C01 local-private case at its empty action head. The
full competing-Claim lifecycle is exercised separately by `hapa_language/smoke.py`
and `tests/test_governance_service.py`; the screenshot is visual evidence, not a
claim of completed community review.

## Scorecard

| Surface | A | B | C | D | E | Total | Grade |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | --- |
| Evidence Review Studio | 2 | 2 | 2 | 2 | 2 | 10 | A — on-standard |

## Findings

### Evidence Review Studio

No open P0–P3 design findings remain in this pass. The implementation work is
tracked by application board card `hlang-review-workbench`; no separate Design
Guild defect card was created because the re-audited surface has no scored
violation.

- **A — Tokens & Identity (2/2).** The surface uses the established Hapa neon
  tokens, deep neutral base, glass panels, luminous hairlines, system typography,
  and monospace tracked operator labels. Evidence: `web/styles.css:610`,
  `web/styles.css:618`, desktop screenshot.
- **B — Cards & Components (2/2).** Exact targets, case state, facets, dissent,
  decisions, action history, and projected Claims render at appropriate Hapa-card
  granularity. State combines symbols, labels, and color; provenance remains
  visible through target version, actor, digest, evidence, scope, head, and action
  IDs. Evidence: `web/index.html:579`, `web/index.html:597`,
  `web/app.js:2046`, desktop screenshot.
- **C — Motion (2/2).** Selection and hover transitions use the existing Hapa
  timing vocabulary without layout shift. Mobile selection reveals the dossier;
  reduced-motion mode changes that reveal to an immediate scroll and suppresses
  transition motion. Evidence: `web/app.js:2127`, `web/styles.css:994`.
- **D — Operator Functionality (2/2).** The first screen is the working queue,
  dossier, and action composer. Desktop panes are viewport-contained and scroll
  independently; mobile stacks them and reveals selected detail. Loading, empty,
  unauthorized, offline, read-only, error, stale, working, terminal, and success
  states are explicit. Controls are at least 42 px, the case list supports arrow,
  Home, and End keys, and forced-colors mode is covered. Evidence:
  `web/index.html:575`, `web/app.js:1990`, `web/app.js:2127`,
  `web/styles.css:619`, `web/styles.css:1001`, both screenshots.
- **E — Protocol Gates (2/2).** Custody and authority are explicit:
  `local_private`, export `never`, declared authority is unverified, and curated
  views are not consensus. The UI consumes the authenticated API contract, uses
  capability/CSRF gates and deterministic keys, allowlists response fields, and
  does not use browser storage or `innerHTML`. Evidence: `web/index.html:569`,
  `web/app.js:408`, `web/app.js:686`, `tests/test_governance_ui.py:1`.

## Validation

- Live desktop and mobile in-app browser inspection passed.
- JavaScript syntax check passed.
- Governance UI, unique-ID, library, static, and web-security checks passed.
- `prefers-reduced-motion` and `forced-colors` rules are present and covered by
  focused static assertions.
- Raw private-field canaries are removed by the UI allowlist model before render.

## Facelift recommendations

No facelift is recommended. Preserve the resident three-pane desktop geometry,
the stacked mobile selection reveal, and the visible local/private/non-consensus
truth boundary in future changes. Re-audit if the adapter adds a new evidence
lane, action type, or public custody state.
