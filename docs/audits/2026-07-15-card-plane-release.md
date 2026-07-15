# Card-plane offline handoff release audit

Date: 2026-07-15
Board card: `hlang-card-plane`
Scope: deterministic Universal Card envelopes/events, validation-only Anvil
report, dedicated local outbox, strict Overwind receipt import, API/CLI/UI

## Reviewed sources

- Overwind commit: `bb757bbd50bf67203bc6916483e5473bba55612e`
- Anvil commit: `8b4478754c65f6807cfe304fc8632bf9ce8343be`
- Envelope schema SHA-256:
  `0b8e86451dea05f4665eea4d2437dcae90f52e77cfbd7499651bd329e1d66422`
- Event schema SHA-256:
  `c687817dee55d4364aac983d09e2c15a9aeb3a8f1319b3b7b0b424b9d710c398`

## Acceptance evidence

| Obligation | Result | Evidence |
| --- | --- | --- |
| Origin custody remains Hapa Language | pass | canonical origin-scoped IDs, envelope owner/truth, event origin, and package origin all bind `hapa-language-node` |
| Anvil is reversible validation only | pass | embedded report has `forge: false`, `apply: false`, `live_call: false`, `source_unchanged: true`; all ten committed envelopes pass the bounded standard |
| Truth is honest | pass | outer vocabulary is exactly `local_unacknowledged`, `local_stale`, `acknowledged`; aggregate acknowledgement requires all current revisions |
| Imported acknowledgement is strict and bounded | pass | exact accepted and idempotent field sets; `durable is True`; Postgres backend; event/Card/revision/receipt/ledger and outcome-specific bindings; operator attestation is not producer/durability authentication |
| No live mutation path | pass | Card-plane modules import no socket, HTTP, URL, requests, subprocess, or async transport; package says `live_mutation: false` |
| Offline package deterministic | pass | equivalent clean state produces identical canonical JSON and content-addressed package identity |
| Committed catalog cannot be coherently rewritten | pass | standalone validation requires exact ordered C01–C10 membership and the ten pinned authoritative source-content digests; resealed authority, review, Claim, or source changes fail |
| Pinned upstream contracts accept the package | pass | actual Overwind `validate_card_event` at `bb757bbd50bf` accepted all ten events; actual Anvil `evaluate_card` at `8b4478754c65` returned zero gaps for all ten envelopes |
| UI never says staged means synced | pass | control and status copy explicitly say local, never send, not sync, and not acknowledgement |
| Required envelope acknowledgement timestamp is bounded | pass | documentation, source comment, and UI name it origin normalization only; only separate receipt storage advances outer truth |

## Verification commands

```sh
python3 -m unittest tests.test_card_plane
python3 -m unittest tests.test_hapa_manifest tests.test_verification_surfaces
python3 -m unittest tests.test_ui_static tests.test_documentation_suite tests.test_packaging
node --check web/app.js
```

The integrated Card-plane, backup, API, CLI, node-manifest, packaging,
containment, schema, and parity slice passed **94/94** tests in 53.789 seconds
with `ResourceWarning` treated as an error. Cross-repository checks imported
the pinned Overwind and Anvil validator functions locally and evaluated the
offline package in memory. They did not call an endpoint, mutate Anvil, deliver
an event, or prove a Postgres commit.

## Explicit non-claims

- No event was delivered to Overwind during this work.
- No Anvil store, forge, apply, or evaluator endpoint was called.
- No Postgres receipt was fabricated as ecosystem evidence; test receipts are
  isolated synthetic fixtures.
- No receipt producer, trusted channel, or actual Postgres commit is
  cryptographically authenticated by the offline importer.
- No envelope `timestamps.acknowledged_at` value proves delivery.
- No candidate Card became accepted for teaching.
