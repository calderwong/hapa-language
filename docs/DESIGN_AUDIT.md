# Hapa NeoBlade design audit

Current release audit: [`audits/2026-07-15-neoblade-accessibility-live.md`](audits/2026-07-15-neoblade-accessibility-live.md)

Companion static audit: [`audits/2026-07-15-neoblade-accessibility.md`](audits/2026-07-15-neoblade-accessibility.md)

Standard: Hapa NeoBlade / NeonBlade Operator v1.3

Scope: `web/index.html`, `web/styles.css`, and `web/app.js`

Release result: **10/10 · A** (`A2 B2 C2 D2 E2`)

The shell meets the token, Card, motion, accessibility, and protocol contracts. Five card-first findings were repaired in this pass: persistent acknowledgement for danger notices, exact-read truth during recovery selection, live-node focus after conflict-list rerender, top-aligned portfolio detail, and explicit listbox/action/detail semantics.

The current authenticated live-browser pass exercised keyboard rerender, focus movement, independent danger dismissal, rapid recovery selection, selected/detail pairing at desktop and 390 × 844, horizontal reflow, and browser-console health. Dedicated executable contracts cover reduced motion and forced colors; the audit records why renderer preference emulation was not claimed.

## Release evidence

- Desktop and narrow-phone captures cover Atlas, Character Sheet, Conflict, Recovery, and persistent danger alerts.
- Arrow/Home/End navigation remains focused on the live selected option after rerender.
- Reduced-motion and forced-colors source paths are release-blocking executable tests; state never depends on color or motion alone.
- The exercised authenticated browser paths reported zero uncaught console errors.

The live audit contains the runtime matrix, formal A–E score, evidence provenance, screenshots, resolved findings, and exact executable checks.
