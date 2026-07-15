# NeoBlade accessibility and operator audit — 2026-07-15

Auditor: Codex design/accessibility lane

Standard: Hapa NeoBlade / NeonBlade Operator v1.3

Canonical sources: `HAPA_DESIGN_SYSTEM.md`, `DESIGN_AUDIT_CHECKLIST.md`, `hapa-neon.css`, `hapa-neon.tokens.json`, `TRANSITIONS.md`, `hapa-transitions.css`, `CARDS.md`, `hapa-card.css`, `controls.css`, `panels.css`, `library.css`, and `COMPONENTS.md` from `/Users/calderwong/Desktop/hapa-design-system`

Product protocol sources: `/Users/calderwong/Desktop/hapa/docs/HAPA_PROTOCOL_STANDARDS.md`, `docs/PRODUCT_REQUIREMENTS.md`, `docs/ARCHITECTURE.md`, and `docs/THREAT_AND_ASSUMPTION_REGISTER.md`

Scope: `web/index.html`, `web/styles.css`, `web/app.js`, and `tests/test_design_accessibility.py`

## Outcome

**Static score: 9/10 · Grade A (`A2 B2 C2 D1 E2`).**

All five card-first findings discovered in this pass have targeted code repairs and executable static contracts. The operator score remains 1/2 until a current real-browser pass supplies keyboard, viewport, forced-colors, reduced-motion, and console evidence. This report does not claim that pass, and it does not reuse historical screenshots as current evidence.

## Formal A–E score

| Gate | Score | Static evidence | Remaining evidence |
| --- | ---: | --- | --- |
| A · Tokens and identity | 2/2 | Canonical deep surfaces, semantic cyan/gold/green/red accents, system/mono typography, hairlines, focus rings, and type-driven Card accents are centralized in `web/styles.css`. | None for the static gate. |
| B · Cards and components | 2/2 | Card identity and granularity remain explicit. Atlas, portfolio, contribution, governance, conflict, and recovery selections expose written state plus stable detail relationships. | Confirm selected state visually in live captures. |
| C · Motion | 2/2 | Selection reveal uses task-oriented movement only; `prefers-reduced-motion` removes animation and swaps smooth reveal for immediate movement. | Confirm the media-query path in a browser. |
| D · Operator functionality | 1/2 | Semantic landmarks, skip navigation, native buttons, vertical listboxes, roving focus, durable danger acknowledgement, loading truth, responsive reveal, and forced-color rules have executable static checks. | Complete the live operator script below. |
| E · Protocol gates | 2/2 | Truth states avoid inferred custody/mastery/acknowledgement; exact-detail reads clear stale recovery detail; local assets, CSP, text-only rendering, and same-origin session rules remain intact. | None for the static gate. |

The pre-remediation snapshot also scored 9/10 at this coarse scale, but contained five actionable findings. A–E scoring is a release summary, not a substitute for finding closure.

## Card-first findings and repairs

Each item was filed as its own Design Guild card before implementation. Design Guild closure must wait for the live evidence pass.

| Priority | Finding | Repair | Static contract |
| --- | --- | --- | --- |
| P0 | Danger notifications auto-dismissed and could be replaced before acknowledgement. | Danger items are individual `role="alert"` nodes, remain until their native Dismiss button is activated, and do not share the success-only timer. The notification region can hold multiple items without clipping the viewport. | `test_danger_notifications_persist_until_explicit_acknowledgement` |
| P0 | Selecting a recovery snapshot left the prior snapshot detail visible during the exact read. | Selection immediately clears the prior record, marks detail busy, shows explicit pending truth, validates digest/version before render, and keeps failure copy non-inferential. | `test_selection_to_detail_reveal_is_top_aligned_responsive_and_motion_safe` |
| P0 | Conflict arrow navigation focused an option node detached by synchronous rerender. | The handler resolves and focuses the newly rendered option by artifact identity; filtered selections receive a valid roving tab stop. | `test_conflict_roving_focus_targets_the_newly_rendered_option` |
| P1 | Character Sheet selection could leave the resident dossier scrolled below its heading. | Every selection resets the dossier to its top; stacked layouts reveal and focus it with a reduced-motion-aware path. | `test_selection_to_detail_reveal_is_top_aligned_responsive_and_motion_safe` |
| P2 | Composite Card selection/action semantics were inconsistent across studios. | Contribution, review, conflict, and recovery lists declare vertical listbox orientation; recovery actions are a labelled group; dynamic options/cards expose their controlled detail target. | `test_composite_card_lists_expose_orientation_selection_and_detail_relationships` |

## WCAG-oriented contract review

This mapping records implementation intent and static evidence; it is not a conformance certification.

| Concern | Contract in this revision |
| --- | --- |
| Keyboard and focus — 2.1.1, 2.4.3, 2.4.7, 2.4.11 | Skip navigation, native controls, arrow/Home/End listbox navigation, valid post-rerender focus, top-aligned selection detail, and explicit `:focus-visible` styling. |
| Status and errors — 3.3.1, 4.1.3 | Per-item success statuses and danger alerts; danger requires explicit acknowledgement; recovery exact reads expose busy/pending/error truth without showing stale facts. |
| Relationships and names — 1.3.1, 2.5.3, 4.1.2 | Labelled listboxes, vertical orientation, selected/pressed state, action grouping, and `aria-controls` links from selectable Cards/options to resident detail. |
| Contrast and non-color state — 1.4.1, 1.4.3, 1.4.11 | Written labels and symbols accompany state color; forced-colors rules cover focus, selected Cards, recovery options, danger buttons, and notification surfaces. |
| Reflow and motion — 1.4.10, 2.3.3 | Resident detail becomes stacked at defined breakpoints; selection reveal is top-aligned; reduced-motion replaces animated/smooth movement with immediate state change. |

## Card mechanics and selection-to-detail

- Atlas Card selection retains visible `aria-pressed` state, resets the evidence inspector to its top, and reveals the resident detail only when the layout stacks.
- Character Sheet Card selection resets the dossier before any responsive reveal and preserves written observation/uncertainty truth.
- Recovery uses a single roving listbox selection linked to a resident detail and a separately labelled action group. The prior exact record is removed before the new exact read.
- Conflict list navigation preserves Card identity through rerender by refinding the new option with the selected artifact ID.
- Contribution and evidence review options expose their resident receipt/detail targets; the Card remains the identity and navigation primitive while actions remain native controls.

## Executable static evidence

Run from the repository root:

```text
python3 -m unittest tests.test_design_accessibility -v
python3 -m unittest tests.test_ui_static tests.test_portfolio_ui tests.test_recovery_integration -v
node --check web/app.js
```

`tests/test_design_accessibility.py` guards durable danger acknowledgement, composite-list semantics, live-node conflict focus, Atlas/portfolio/recovery reveal behavior, busy truth, reduced motion, forced colors, and visible focus. Adjacent suites guard the existing CSP/session shell, portfolio truth model, and recovery surface/model behavior.

## Live evidence script — intentionally open

Use a current build and record viewport, input method, media preferences, result, console state, and capture path for every step.

1. At 1440 × 900, enter Atlas, keyboard-select a Card near the end of the list, and verify that selected state remains visible while the resident inspector begins at its heading. Traverse inspector tabs and return focus to the selected Card.
2. At a stacked tablet viewport (approximately 820 × 1180), repeat Atlas selection using Arrow keys and Enter. Verify top-aligned reveal without obscuring the target or losing the selected Card state.
3. At 390 × 844, select a deep Character Sheet Card. Verify that its dossier begins at the heading, focus is visible, the page does not scroll sideways, and observation/uncertainty labels remain readable.
4. At 390 × 844, select two different recovery snapshots in quick succession. Verify that the old record disappears while the new exact read is pending, `aria-busy` resolves, and the selected option/detail pairing remains correct.
5. In Conflict resolution, filter the list, then navigate with Arrow Up/Down, Home, and End. Verify focus always lands on the visible selected option after each rerender.
6. Trigger one success and two danger notifications. Verify success clears after its timer, each danger remains independently available, and keyboard activation of each Dismiss control removes only that alert.
7. Repeat representative selection, focus, partial, conflict, success, and danger states with reduced motion enabled, then with forced colors enabled. Verify state remains distinguishable without motion or authored color.
8. Confirm the browser console contains no uncaught errors throughout the run.

Suggested current evidence names:

- `2026-07-15-neoblade-atlas-desktop.png`
- `2026-07-15-neoblade-atlas-stacked.png`
- `2026-07-15-neoblade-portfolio-phone.png`
- `2026-07-15-neoblade-recovery-phone.png`
- `2026-07-15-neoblade-forced-colors.png`
- `2026-07-15-neoblade-keyboard-report.md`

If all steps pass, publish a supplemental live audit and raise D to 2/2, yielding 10/10. If any step fails, file one Design Guild card per distinct finding before changing code.

## Residual risk

No known static P0–P3 defect remains in this scoped revision. The sole open release condition is authentic browser evidence. Until that evidence exists, do not describe the responsive, keyboard, reduced-motion, forced-color, or console runtime paths as verified.
