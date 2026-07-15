# NeoBlade live accessibility and operator audit — 2026-07-15

Auditor: Codex release lane

Standard: Hapa NeoBlade / NeonBlade Operator v1.3

Companion static audit: [`2026-07-15-neoblade-accessibility.md`](2026-07-15-neoblade-accessibility.md)

Build under test: the working tree that contains the five card-first repairs described by the companion audit. The authenticated loopback service used an isolated audit state root; no personal learner state or external service was involved.

## Outcome

**Release score: 10/10 · Grade A (`A2 B2 C2 D2 E2`).**

The live pass closes the operator-evidence point left open by the companion audit. Desktop and 390 × 844 Chrome runs kept the selected Card and its resident detail visibly paired, produced no horizontal overflow, preserved exact truth/status copy, and reported no uncaught console errors. Keyboard rerender, rapid recovery selection, and independent danger acknowledgement were exercised directly. Reduced-motion and forced-color behavior remain guarded by executable source contracts because the available controlled-browser surface did not expose safe renderer preference emulation; no operating-system preference was changed for the audit.

This is a scoped product audit, not a WCAG conformance claim.

## Runtime matrix

| Surface | Input / state | Result |
| --- | --- | --- |
| Meaning Atlas · desktop 1280 × 720 | Native Card activation; inspector Arrow Right | C10 remained selected; inspector began at `scrollTop = 0`; tab selection and focus moved from Overview to Relations. |
| Character Sheet · desktop 1280 × 720 | Japanese scope; C03/C09 selection | Resident dossier reset to `scrollTop = 0`; selected Card and dossier heading were visible together. |
| Lineage & Conflicts · desktop 1280 × 720 | Arrow Down, End, Home after synchronous rerender | Active option indexes were 1, 2, then 0; each rerender retained exactly one `tabindex="0"` and matching `aria-selected="true"`. |
| Sync & Recovery · desktop 1280 × 720 | Two retained snapshots; second then first without an intervening wait | Final selection was snapshot 1, detail used the matching digest/version, `aria-busy="false"`, and detail `scrollTop = 0`; no stale record remained. |
| Notifications · desktop 1280 × 720 | Service unavailable; refresh invoked twice | Two independent danger alerts remained. Each exposed a 66 × 42 px Dismiss control; dismissing one left exactly one alert. |
| Meaning Atlas · Chrome 390 × 844 | C10 selected | `innerWidth = 390`; body client/scroll widths were both 379 px; selected Card and resident inspector were visible together. |
| Character Sheet · Chrome 390 × 844 | Japanese scope; C09 selected | Body client/scroll widths were both 379 px; dossier `scrollTop = 0`; written uncertainty and selected-language truth remained visible. |
| Sync & Recovery · Chrome 390 × 844 | Two rapid selections | Body client/scroll widths were both 379 px; selected snapshot and matching exact detail were visible together; `aria-busy` resolved false. |
| Console | Entire authenticated desktop pass, including the expected network-failure path | 0 captured log entries; 0 uncaught errors. |

## Media-preference contracts

The release does not change a user's macOS or browser accessibility preferences merely to create evidence. The controlled browser exposed viewport control but no reduced-motion or forced-colors renderer override. Those paths are therefore certified by dedicated executable contracts rather than a claimed live toggle:

- `test_selection_to_detail_reveal_is_top_aligned_responsive_and_motion_safe` verifies that reduced motion disables animation and selects immediate reveal behavior.
- `test_forced_colors_and_focus_states_cover_repaired_components` verifies forced-color focus, selection, notification, recovery, and danger-control rules.
- `test_danger_notifications_persist_until_explicit_acknowledgement` and `test_conflict_roving_focus_targets_the_newly_rendered_option` cover the behavior that must remain usable when authored motion/color is absent.

This bounded limitation is evidence provenance, not a known product defect: all affected behavior is native-control or written-state driven, and no release state depends on authored color or animation alone.

## Captures

- [`screenshots/2026-07-15-neoblade-atlas-desktop.png`](screenshots/2026-07-15-neoblade-atlas-desktop.png)
- [`screenshots/2026-07-15-neoblade-portfolio-desktop.png`](screenshots/2026-07-15-neoblade-portfolio-desktop.png)
- [`screenshots/2026-07-15-neoblade-conflict-keyboard.png`](screenshots/2026-07-15-neoblade-conflict-keyboard.png)
- [`screenshots/2026-07-15-neoblade-recovery-desktop.png`](screenshots/2026-07-15-neoblade-recovery-desktop.png)
- [`screenshots/2026-07-15-neoblade-persistent-errors.png`](screenshots/2026-07-15-neoblade-persistent-errors.png)
- [`screenshots/2026-07-15-neoblade-atlas-phone.png`](screenshots/2026-07-15-neoblade-atlas-phone.png)
- [`screenshots/2026-07-15-neoblade-portfolio-phone.png`](screenshots/2026-07-15-neoblade-portfolio-phone.png)
- [`screenshots/2026-07-15-neoblade-recovery-phone.png`](screenshots/2026-07-15-neoblade-recovery-phone.png)

## Executable release evidence

```text
python3 -m unittest tests.test_design_accessibility -v
python3 -m unittest tests.test_ui_static tests.test_portfolio_ui tests.test_recovery_integration -v
node --check web/app.js
```

The independent root run completed all 24 focused tests successfully. JavaScript syntax and staged-diff checks also passed.

## Finding closure

All five Design Guild findings are closed by code, targeted tests, and the live evidence above:

1. Danger notifications persist independently until explicit acknowledgement.
2. Recovery selection clears prior exact detail before the new read and never presents a stale selected/detail pair.
3. Conflict list keyboard focus resolves against the newly rendered live option.
4. Character Sheet detail resets and reveals from its heading.
5. Composite Card/list/action semantics expose orientation, selection, grouping, and controlled detail.

No known P0–P3 accessibility or operator defect remains in this scoped revision.
