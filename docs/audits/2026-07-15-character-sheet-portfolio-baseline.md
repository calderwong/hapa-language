# Hapa Design Audit — Character Sheet portfolio baseline (2026-07-15)

Auditor: Codex `/root/ui_shell`
Standard: `HAPA_DESIGN_SYSTEM.md` v1.3
Scope: Character Sheet and delayed-review browser surface
Entry files: `web/index.html`, `web/app.js`, `web/styles.css`

This immutable baseline records the pre-pass surface represented by `HEAD`
before the `hlang-portfolio-review` browser work. The active product-board card
already owns the findings and acceptance evidence.

## Scorecard

| Surface | A | B | C | D | E | Total | Grade |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | --- |
| Character Sheet / Review Queue | 2 | 1 | 2 | 0 | 1 | 6/10 | C |

## Findings

### Character Sheet / Review Queue

- [P1] The pre-pass dossier exposed only five latest readouts rather than the
  returned per-Card Character Sheet dimensions, strength, uncertainty, and
  trajectory. Evidence: pre-pass `web/index.html:375-379` and
  `web/app.js:3000-3010`.
- [P1] There was no selectable concept collection or resident detail result, so
  the selection-to-detail protocol could not be met. Evidence: pre-pass
  `web/index.html:375-379`.
- [P1] Review rows showed only a Card code/status and time; they did not explain
  the returned completion quality, evidence gap, or why delayed recall was
  scheduled. Evidence: pre-pass `web/app.js:3012-3034`.
- [P2] The surface used Neoblade tokens and panels but not the Character Sheet
  dossier/meter/record grammar. Evidence: pre-pass `web/styles.css:375-380`.
- [P1] A multilingual Card could not be inspected by language scope, leaving the
  board acceptance for per-language visibility unmet. Evidence: pre-pass
  `web/index.html:375-379`.

## Facelift recommendations

1. Build a contained concept-list/resident-dossier/review-console layout.
2. Project the exact protected per-Card dimension summaries through an
   allowlisted browser model.
3. Show evidence strength, uncertainty, source truth, latest retention, and
   reversible credit without ranks or a mastery claim.
4. Explain every review from only returned due time and completion quality.
5. Provide language-scope organization with an explicit multilingual-Card
   limitation, narrow-screen reveal, keyboard navigation, and live responsive
   screenshot evidence.
