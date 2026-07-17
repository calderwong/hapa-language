# Prototype 0.1 release evidence

Status: verified local Prototype 0.1 release

Reviewed: 2026-07-15

Release identity: `hapa-language-0.1.0-local`

Hapa Language is complete as a **verified local Prototype 0.1**: a learner or
curator can launch the managed local service, use the Hapa Neoblade web UI,
drive the same application core through the deterministic JSON CLI or loopback
API, work through the ten-Card semantic stress slice, inspect provenance and
dissent, preserve private practice evidence, recover local state, and stage a
bounded Card-plane handoff. This is not a production, cultural-validation, or
pedagogical-effect claim.

The machine-readable packet is `release/manifest.json`. It ships in the wheel
but is not a live health response or a source of learner state. It is a dated
Prototype evidence index, not a current-worktree digest inventory or executable
custody authority. Current Wiktextract launcher, fixture-boundary, and
supervisor custody is deliberately scoped to
`release/wiktextract-boundary-manifest.json` and its SHA-256 sidecar.

## Automatic same-machine browser session

The current launcher opens a clean loopback URL and the first-party page
automatically creates or resumes a short-lived same-origin session. No browser
bootstrap code is generated, printed, copied, pasted, placed in the URL, or
stored in the runtime receipt. The HttpOnly, SameSite=Strict cookie remains
unreadable to JavaScript and the CSRF value stays in page memory. Invalid,
revoked, expired, and near-expiry sessions rotate automatically. An obsolete
credential-shaped root query is discarded by a clean-path redirect. This
current contract supersedes the manual-claim behavior recorded in the earlier
dated security audit; that audit remains historical evidence. See the
[2026-07-15 automatic local-session supersession audit](audits/2026-07-15-automatic-local-ui-session.md).

## Evidence classes

| Class | Verified release evidence | Boundary |
| --- | --- | --- |
| Runtime | UI, CLI, and API share stable IDs, core transitions, truth labels, receipts, and isolated local state | loopback/local workstation only |
| Local cross-repository contract | Exact ten-event envelopes pass the pinned Overwind validator; the pinned Anvil evaluator returns no required-path gaps | no live endpoint, network delivery, forge, apply, or external custody |
| Fixture/scaffold | Golden fixtures, ten Cards, source registry, schemas, deterministic outbox, backup/replay fixtures | fixtures are synthetic or candidate and are not production observations |
| Candidate content | C01–C10 remain plural, cited, and inspectable | not accepted for teaching and not community consensus |
| Human-review gap | Native-speaker/community review, educator review, rights completion, accessibility user testing | explicitly deferred; no inferred approval |
| Production evidence | None claimed | no production deployment, internet scale, SLO, hostile-peer, multi-device, or live screen-reader certification |

## Reproducible verification

Run from the repository root with Python 3.9 or newer:

```sh
python3 -W error::ResourceWarning -m unittest discover -s tests -t . -q
python3 -m hapa_language --state-root /tmp/hapa-language-release-smoke smoke
python3 -m unittest tests.test_documentation_suite tests.test_documentation_ui tests.test_hapa_manifest tests.test_packaging
```

The canonical release run passed 568 of 568 tests in 154.891 seconds with
resource warnings treated as errors. The isolated smoke passed all 79 checks in
3.166 seconds, and the release documentation/node/clean-wheel gate passed 13 of
13 tests in 9.216 seconds. The post-correction security/lifecycle gate passed
45 of 45 tests in 8.088 seconds. The focused Card-plane quality gate separately
passed 94 of 94 tests. The independent audit also verified exact package
assets, the documentation manifest, coherent C01–C10 tamper rejection, and a
complete offline export → stage → receipt → backup → restore cycle.

Live automatic-session proof used the relaunched canonical managed server at
`http://127.0.0.1:8893/`. The browser stayed on the clean URL, authenticated
without a code or password field, loaded all ten Cards behind the first-run
screen, kept the connection panel hidden, resumed successfully after reload,
and recovered an obsolete credential-shaped root bookmark onto `/`. There were
zero console errors. The earlier responsive Card-plane proof remains valid:
desktop 1280×720 and phone 390×844 rendered ten immutable Card events without
horizontal overflow; the phone flow staged all ten locally and downloaded the
offline bundle while preserving the visible truth that staging/download is
neither delivery nor acknowledgement.

## Ecosystem custody

- Application implementation: this standalone Git repository; implementation
  baseline `a92bf90546fc25ec6bac49cd8140dca7d0be1e21`.
- Coordination: Overwatch project `hapa-app-hapa-language` with 65 of 65
  dependency-ordered Hapa work Cards Done, with final verification recorded at
  event sequence 339.
- Front door: static node inventory and Hapa Language flow at commit
  `cac0550677dafdc8b47718539c39a5865e5678e4`, including the automatic local UI
  session protocol.
- Overwatch standard: automatic same-machine app sessions at commit
  `2d1ef53b1581a7722df449f0a0ab6186d6851825`.
- Wiki: node, five capability routes, indexes, and Meaning Card learning flow at
  commit `7798081c1fd7f121640a5b5dea9f302243344310`.
- Second Brain: sanitized owner-mediated CLI writeback; exact node-space handles
  `hapa-language-node` and `hapa-app-hapa-language` are retrievable. No direct
  database write was used. Curated article refresh support is committed at
  `fffc2d28b004dda7dbb2ca9baff28cca723ef5a8`.
- Card plane: pinned local contract checks used Overwind
  `bb757bbd50bf67203bc6916483e5473bba55612e` and Anvil
  `8b4478754c65f6807cfe304fc8632bf9ce8343be`.

The app repository is intentionally local-only at this release: Git is
initialized and release commits are present, but no remote was invented without
an owner-selected destination.

## Deferred work and non-goals

- The remaining thirty production Cards in the source roadmap are deferred;
  Prototype 0.1 intentionally ships the ten-Card stress slice.
- Community, native-speaker, educator, and rights review remain required before
  any candidate Card can become accepted teaching content.
- Card-plane transport is offline and operator-mediated. Imported receipts are
  strict operator attestations; producer identity and actual Postgres durability
  are not cryptographically verified offline.
- The Anvil boundary validates required paths only. It does not forge, apply,
  promote, or take custody of Cards.
- Internet discovery, hostile-peer resistance, production scale, live remote
  snapshot ingestion, multi-device parity, and production SLOs are not claimed.
- Automated accessibility and responsive audits do not equal a blanket WCAG or
  physical screen-reader certification.

See [current limitations](LIMITATIONS.md), [publication boundary](PUBLICATION_BOUNDARY.md),
[Card plane](CARD_PLANE.md), and [testing](TESTING.md) for the governing detail.
