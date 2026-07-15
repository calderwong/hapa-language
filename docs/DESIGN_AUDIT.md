# Hapa Design Audit — responsive web shell (2026-07-15)

Auditor: Codex UI lane · Standard: Hapa Neoblade / NeonBlade Operator v1.3  
Scope: `web/index.html`, `web/styles.css`, `web/app.js`, including first-run onboarding and the Library graph console
Method: static markup, stylesheet, JavaScript, and automated contract audit. The requested pointer `/Users/calderwong/Desktop/hapa/docs/neoblade/NEOBLADE_CANONICAL.md` was absent, so this pass used the repository-declared canonical sources in `/Users/calderwong/Desktop/hapa-design-system`: `HAPA_DESIGN_SYSTEM.md`, `DESIGN_AUDIT_CHECKLIST.md`, `hapa-neon.css`, `hapa-neon.tokens.json`, `TRANSITIONS.md`, and `hapa-transitions.css`.

## Scorecard

| Surface | A · Tokens | B · Cards | C · Motion | D · Operator | E · Protocol | Total | Grade |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | --- |
| Responsive web shell + onboarding | 2 | 2 | 2 | 2 | 2 | 10 | A |

The pre-build baseline had no `web/` surface and therefore scored 0/10 (D). This report records the implemented surface, not that empty baseline.

## Findings and evidence

### A · Tokens and identity — 2/2

- Canonical deep surfaces, neon semantic accents, system/monospace typography, hairline glass panels, notch geometry, and 180–240 ms interaction timings are mapped in `web/styles.css:1`.
- Card identity uses `data-card-type`, `data-granularity`, and `data-state`; colors are assigned by type rather than per record in `web/styles.css:92` and `web/app.js:150`.

### B · Cards and components — 2/2

- Onboarding, current mission, library records, documentation records, panels, readouts, badges, and controls use Hapa component grammar from `web/index.html:41` onward.
- Every visible state pairs a written label with a symbol or state light. Onboarding progress adds text and `aria-current`; detail content retains stable identity, source count, validation facets, evidence gaps, and sync custody.

### C · Motion — 2/2

- Step/view materialization and channeling use semantic motion with no hover layout reflow.
- `prefers-reduced-motion` removes loops and smooth scrolling in `web/styles.css:350`; forced colors receive explicit choice, boundary, progress, and focus fallbacks in `web/styles.css:356`.

### D · Operator functionality — 2/2

- A new profile opens a five-step working flow for plural known languages, goals, fixed privacy defaults, unavailable optional channels, and review (`web/index.html:41`). An existing profile bypasses it into the mission workspace (`web/app.js:562`).
- The Library remains a contained master/detail console with independent desktop scrolling. Its inspector is resident on desktop; stacked selection invokes `scrollIntoView()` and resets inspector scroll on mobile.
- Loading, empty, offline, partial, conflict, unauthorized, retry, degraded, and error language is explicit. Onboarding adds focused validation, Back/Next/Review/Finish controls, a small-screen sticky action rail, and Escape-to-current-step focus.

### E · Protocol gates — 2/2

- CSP-compatible local assets and a restrictive policy appear at `web/index.html:8`. Authored API content is placed with `textContent`; `innerHTML` is not used (`web/app.js:17`).
- The one-time bootstrap is pasted into an explicit claim form and cleared after exchange. Query/fragment bootstrap values are removed without exchange, the resulting session is cookie-bound, and CSRF authority is memory-only. No token, browser-readable cookie, local storage, session storage, or IndexedDB persistence is used (`web/app.js:1212`).
- Actions remain disabled unless the authenticated route inventory advertises the exact POST path. Onboarding persists only through `/v1/profile/onboarding`; purpose-specific revocations use `/v1/profile/consent`. Unauthorized mode is deterministic and does not fabricate Cards, profiles, progress, or capability.

## Library graph addendum

- Card type, language, returned graph-object field, truth/review, and evidence filters are visible together. Graph indexing has an explicit protected/loading/partial status instead of silently hiding unindexed Cards.
- The inspector keeps truth facets, source-anchor count, and dissent status above its Overview, Relations, and Evidence & dissent tabs. The selected detail is resident on desktop and brought into view after mobile selection.
- Overlap, broader, narrower, construal, contrast, and disagreement are always written as a six-part reading key. Each is marked asserted or not asserted from the response; missing disagreement explicitly does not imply consensus.
- Source authority, license, permitted use, risk, claim confidence, uncertainty, validation facets, and dissent links remain inspectable. No relation or source is presented as a single canonical authority.
- Full behavior, response mapping, and current data limitations are recorded in `docs/LIBRARY_GRAPH_UI.md`.

## Validation

- `tests/test_ui_static.py` checks required product-space labels, semantic landmarks, skip/focus/live-region wiring, local-only assets, CSP compatibility, same-origin routes, text-only rendering, absence of browser token storage, responsive/reduced-motion/forced-color gates, and draft-copy exclusions.
- `tests/test_onboarding_static.py` checks the five-step UI, non-pivot plural language model, honest unavailable options, exact persistence routes, bypass logic, keyboard states, and responsive fallbacks. `tests/test_onboarding_api.py` exercises private event custody, idempotency, browser session + CSRF, existing-profile bypass data, default-deny grants, and independent revocations.
- `tests/test_library_graph_ui.py` checks browse dimensions, protected graph/source endpoint parity, relation vocabulary and non-authority language, resident detail, keyboard and small-screen behavior, evidence/dissent visibility, text-only rendering, and unique IDs.
- A live screenshot was not available in this environment. Static layout and behavior checks plus live HTTP integration pass; packaged release validation should still exercise a narrow viewport, forced colors, and deep library selection in a real browser.

## Open findings

No static P0–P3 design-system violations remain in the scoped files. Runtime capability actions truthfully stay unavailable until matching service endpoints are advertised.
