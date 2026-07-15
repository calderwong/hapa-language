# Hapa Design Audit — Character Sheet portfolio release (2026-07-15)

Auditor: Codex `/root/ui_shell`
Standard: `HAPA_DESIGN_SYSTEM.md` v1.3 and the Character Sheet reference
Board card: `hlang-portfolio-review`
Scope: private concept portfolio and delayed-review browser surface

## Result

The Character Sheet now presents a selectable, per-language Card portfolio with
all twelve supported dimensions kept separate. Evidence strength, uncertainty,
source truth, latest retention, reversible credit, and plain-language review
rationale are visible without turning an observation into a mastery claim.

| Surface | A | B | C | D | E | Total | Grade |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | --- |
| Character Sheet / Review Queue | 2 | 2 | 2 | 2 | 2 | 10/10 | A |

The immutable baseline is
`docs/audits/2026-07-15-character-sheet-portfolio-baseline.md` (6/10). The
release closes its five findings with a contained three-lane console, resident
dossier, review rationale, Character Sheet visual grammar, and explicit
language-scope organization.

## Truth and custody checks

- The browser model allowlists Card codes/titles/languages, aggregate dimension
  summaries, review schedule/quality, reversible-credit totals, and trajectory
  stages. A canary test confirms raw attempts, transcripts, private fields,
  evidence/lesson/learner identifiers, and consent detail do not survive.
- Self-report stays visible as a bounded observation and is labeled preserved
  with zero credit. Accepted, ignored, and reversed receipts stay separate.
- A multilingual Card repeats in the language scopes it touches, accompanied by
  the limitation that this is shared Card evidence, not isolated per-language
  ability. No source language or pivot is chosen.
- Review explanations use only returned due time and completion quality. An
  invalid time fails closed as unavailable; no urgency or priority is invented.
- No service, API, CLI, schema, retention-setting, or sync behavior changed.

## Live browser audit

A disposable private-local learner fixture exercised Japanese, Italian,
Korean, and English Card scopes, a delayed-retention observation, a
pronunciation self-report, gesture evidence, a teach-back observation, one
reversal, and two scheduled reviews. The fixture and its generated credentials
were deleted after the audit.

### Desktop — 1440 × 1000

- Selected Japanese `C01` remained visible beside its resident dossier and the
  two-item review queue.
- The selected view showed 11 linked observations across 7 of 12 dimensions,
  evidence strength/uncertainty readouts, latest coded retention, and both
  complete-evidence and evidence-gap review rationales.
- Artifact: `character-sheet-portfolio-desktop.jpg`.

### Mobile — 390 × 844

- The page stacked summary, collection, dossier, retention, review queue, and
  ledger without horizontal overflow (`body.scrollWidth` and
  `body.clientWidth` both measured 379 CSS pixels beneath the scrollbar).
- Selecting a Card revealed and focused the dossier. Keyboard `End` selected
  `C09`; `Home` returned selection to `C01`.
- Artifacts: `character-sheet-portfolio-mobile.jpg`,
  `character-sheet-portfolio-mobile-selected.jpg`,
  `character-sheet-portfolio-mobile-retention.jpg`, and
  `character-sheet-review-mobile.jpg`.

The protected application origin emitted no browser console entries. Warnings
from unrelated installed Chrome extensions were excluded from the application
log result. The temporary viewport override was reset and the browser audit was
finalized.

## Automated gates

```text
python3 -m unittest discover -s tests -p 'test*.py'
Ran 230 tests in 43.746s — OK

python3 -m unittest \
  tests.test_portfolio_ui tests.test_ui_static tests.test_web_security \
  tests.test_voice_pronunciation_ui tests.test_lesson_player_ui \
  tests.test_golden_fixtures
Ran 42 tests in 4.751s — OK

node --check web/app.js
git diff --check
OK
```

The focused gate includes the canonical golden-fixture equality check across
application core, protected API, and JSON CLI, plus the browser payload contract.

## Release files

- `web/index.html`
- `web/app.js`
- `web/styles.css`
- `tests/test_portfolio_ui.py`
- `docs/CONCEPT_PORTFOLIO.md`
- `docs/audits/2026-07-15-character-sheet-portfolio-baseline.md`
- `docs/audits/2026-07-15-character-sheet-portfolio-release.md`

## Honest residuals

The protected projection supplies the latest retention observation but not its
timestamp, so the UI does not invent a “last practiced” time. Practice evidence
is Card-scoped rather than response-language-scoped, so the language selector is
an organizing lens rather than a language-specific mastery model. Evidence
remains a private, schema-validated local attestation and is not independently
verified pedagogical proof.
