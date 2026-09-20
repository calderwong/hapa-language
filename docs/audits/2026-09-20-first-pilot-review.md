# First pilot review edition — implementation verification

Date: 2026-09-20. Scope: editorial preview only, not first teaching release.

## Software verification

- Final clean staged snapshot (excluding all pre-existing corpus edits):
  50 tests passed across review edition, documentation, UI, service, CLI and
  HTTP security, with loopback permission. An earlier unprivileged snapshot
  run had two documentation HTTP setup denials; the permitted rerun passed.
  This verifies the coherent staged feature without relying on dirty work.

- Core/CLI/service suite: 29 tests passed. The same initial 36-test run had
  seven HTTP setup errors from sandbox loopback restrictions, not assertions.
- HTTP security suite rerun with loopback permission: all seven passed,
  including unauthenticated denial, session authorization and exact shared-core
  review-edition parity. Test servers closed their threads and temporary roots.
- Documentation/UI/core focused suite: 21 passed. Counts overlap the seven
  new core tests and must not be summed as independent test coverage.
- `node --check web/review-edition.js`: passed.
- Existing corpus-import changes were present before this task and preserved;
  they were not included in this feature's focused source commit.

Tests do not establish pedagogical effectiveness, source licensing clearance,
independent reviewer acceptance, acoustic similarity or production readiness.

## Live UI observations

Opened the loopback `/review-edition` in the Codex browser against isolated
temporary state. Confirmed two drafts/twelve target/zero reviewed, selection
between P01/P02, first answer reveal, and correct draft-scoped note retention.
A synthetic test note on P02 did not appear on P01 and returned on P02; it was
cleared after verification. No human decision was manufactured or submitted.

Viewed desktop at the default 1280×720 browser viewport and mobile at
390×844. Desktop selection retained the visible master list and reset the
resident inspector. Mobile selection scrolled directly to the selected draft.
Screenshots were inspected in the task; no screenshot files or private browser
state are committed. Temporary viewport override was reset. Feedback-download
contents have code-level review, not a claimed live downloaded-file audit.

## Neoblade audit

This is an additive surface, not a restyle of the app. Local tokens map to
the canonical Hapa Neoblade design system; no external component dependency
was introduced. Evidence: `web/review-edition.{html,css,js}` and the live
observations above.

| A: tokens | B: Cards | C: motion | D: operator | E: protocol | Total |
| --- | --- | --- | --- | --- | --- |
| 2 | 2 | 2 | 2 | 2 | 10/10, bounded audit |

Card type drives the lore accent. Mini/detail Cards have text truth labels,
provenance, selection and visible focus. Motion is limited to short control
transitions with reduced-motion override; no distracting loops. UI handles
loading, unavailable, empty and retry. Text is rendered with `textContent`;
source links are HTTPS-only and open with `noopener noreferrer`. Notes remain
in page memory, not localStorage or a publication ledger. The header links
owning documentation. This audit is not a broad accessibility certification.

## Process boundary and retained runtime

The read core performs no network or child process work. The managed launcher
was inspected: one Python module worker at depth one, no watcher/retry tree,
12-second startup wait and controlled termination on failed startup; worker
owns its lifecycle receipt. Existing HTTP request handling was not changed.
Verification calls use existing file-based unittest modules; their owned
HTTP test servers close on teardown. No new worker implementation was added.

One intentional managed loopback server remains on port 8893 for Calder's
review; it uses a separately created temporary state root, not the real
learner store. The exact cleanup handle is recorded in private task/board
operator evidence; use the app's authenticated `server stop` command with
that state root, not a broad process kill. This retained review server is an
explicit deliverable, not a claim of returning to zero live processes.

## Remaining release gates

Independent bilingual and teaching review; rights-cleared natural contexts
and byte-locked source evidence; calibrated discovery/assessment; real
per-Card Hypercore birth/history; governed forge and Card-plane receipt;
six-language/twelve-Card coverage; learner transfer and delayed-retention
evaluation. None is satisfied by this preview or its test results.
