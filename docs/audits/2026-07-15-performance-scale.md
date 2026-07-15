# Performance and scale audit — 2026-07-15

Status: **pass**
Result: **35/35 budget, invariant, and pinned-identity checks passed**
Run ID: `hapa-language-performance-6ed1cc07-320dcacb5c26-default`
Recorded: `2026-07-15T18:32:18Z`
Contract: `hapa.language.performance-report.v1`

## Decision

Prototype 0.1's bounded engineering performance gate passes on the measured
workstation. No optimization was made: every default budget passed, and the
existing integrity/privacy/order paths remain unchanged.

This audit is a synthetic regression result, not a production SLO, capacity
plan, user-experience study, pedagogical finding, community validation, or
internet-peer test.

## Measured host and provenance

- macOS 26.2, Darwin arm64
- Python 3.9.6 at `/Library/Developer/CommandLineTools/usr/bin/python3`
- Node v25.2.1
- Headless Chrome 150.0.0.0 at `/Applications/Google Chrome.app/Contents/MacOS/Google Chrome`
- Git baseline: `6ed1cc07331eb60e2b9e815360b292f05f1f8ad7`
- Worktree clean: `false` (performance sources and release evidence were not yet
  committed; Git cleanliness is disclosure only, not byte provenance)
- Closed input manifest: 120 entries / 2,467,451 bytes
- Manifest tree digest: `320dcacb5c26df754b4e665d03162530b13cf9e9f0bc91a3d6a514ff8fb32862`
- [Canonical JSON report](2026-07-15-performance-scale.json) SHA-256:
  `ce8ba8023b871675bee41595215176ec0c633f34e8e2b7ef2feeb411d75f38b2`
- Total harness duration: 28.634887 seconds
- Runner maximum RSS: 109,854,720 bytes
- Completed child-process maximum RSS aggregate: 570,916,864 bytes; this is a
  high-water aggregate, not steady-state browser memory

The report's `input_manifest` is the byte-binding source of truth. It contains
the selection contract plus every path, byte count, and SHA-256 for all regular
benchmark sources (excluding generated caches), every recursive
`hapa_language/**/*.py` module, all schema and committed data files, and
`web/index.html`, `web/styles.css`, and `web/app.js`. Symlinks fail the run. The
tree digest canonically binds the selection contract and all 120 entries.

## Dataset

| Lane | Shape |
| --- | --- |
| One-shot process probe | 7 fresh-state processes; 7 existing-state reopens; 31 warm reads; 10 committed Cards; external wall time includes interpreter/import, service construction, one Cards read, JSON output, and process exit |
| Closed catalog | 99 identity-rewritten synthetic Cards; 5 process loads; 10 warm reads; 399 files / 2,157,986 fixture bytes |
| History | 5,000 private non-exportable events; one feed; 5,000 projections; 512-byte synthetic projection state |
| Peer cache | 100 sequential snapshots; 25 objects each; 2,500 object instances; verified fixture custody; no media |
| Browser | 1,000 Card rows, 1,000 review rows, 1,000 observed dimension rows; reverse input order; 21 model and 9 render samples |

Pinned default fixture identities:

- synthetic catalog: `759d9345ece3e3adb6f3c5c20d3e4cea86d72b829cd3fcc01a23925d131838df`
- private event stream: `0e027e5aec581f626a06d1c7a8e85dd4312b5153da3f08a0e9f46dfb96ce1e9d`
- latest peer snapshot: `3cc74baf485bec488daad1bf8d3c020a24373a7916006464e8aed18623efa107`

## Results

Timing values are milliseconds unless a row says otherwise.

| Metric | p50 / actual | p95 / total | Budget | Result |
| --- | ---: | ---: | ---: | --- |
| Fresh-state one-shot process + service init + Cards read/output/exit | 89.048 | 108.910 | 500 p95 | pass |
| Existing-state one-shot process + service init + Cards read/output/exit | 78.718 | 83.756 | 500 p95 | pass |
| Warm Cards read | 0.111 | 0.132 | 10 p95 | pass |
| Warm readiness read | 1.439 | 1.804 | 50 p95 | pass |
| 99-Card process load | 187.100 | 192.498 | 2,000 p95 | pass |
| 99-Card warm listing | 0.920 | 1.151 | 25 p95 | pass |
| Private append | 3.516 | 5.557 | 15 p95 | pass |
| 5,000 appends | — | 19.383 s total | 60 s | pass |
| 5,000-projection rebuild | — | 156.471 | 2,000 | pass |
| 5,000-event chain verification | — | 129.508 | 2,000 | pass |
| Private-history footprint | — | 28,454,912 bytes | 67,108,864 bytes | pass |
| Peer snapshot store | 8.851 | 12.270 | 100 p95 | pass |
| 100 snapshot stores | — | 0.941 s total | 10 s | pass |
| Peer list / get / verify | — | 1.149 / 1.236 / 2.126 | 500 / 100 / 100 | pass |
| Peer-cache footprint | — | 1,885,092 bytes | 33,554,432 bytes | pass |
| Node portfolio model | 28.377 | 30.993 | 200 p95 | pass |
| Node application render with fake DOM | 3.121 | 4.312 | 100 p95 | pass |
| Headless-Chrome portfolio model | 28.200 | 29.300 | invariant | pass |
| Headless-Chrome DOM/CSS/layout render | 46.200 | 51.500 | 500 p95 | pass |
| Headless-Chrome forced layout | — | 0.100 | 250 | pass |

History replay checked all 5,000 events and reproduced the same projection
digest, `c042bce8cc9e42cbc0c2b66cbf0e6452d6a4d329557641d892e3d8b38ecf05f0`.

The real browser produced 1,000 rendered Card items / 12,000 descendants,
preserved server input order, sorted the portfolio model lexicographically,
used CSS Grid, and returned nonzero geometry of 695 × 102,807.359 CSS pixels.
The very tall geometry is an intentional stress fixture, not a recommended
product layout.

## Browser shell condition

Chrome 150 emitted a complete DOM result but retained output pipes after the
dump on this host. The harness therefore applies a four-second shell cap and
records `forced_timeout=true`. This does not enter the in-page timing samples.
The result is accepted only when the complete base64 marker parses, ordering and
count invariants pass, and layout width and height are nonzero. A missing or
partial marker fails the run.

## Commands and verification

```sh
python3 -m unittest tests.test_performance_contract -v
node --check benchmarks/browser_benchmark.mjs
python3 -m py_compile benchmarks/fixtures.py benchmarks/run_performance.py tests/test_performance_contract.py
python3 benchmarks/run_performance.py --profile default
shasum -a 256 docs/audits/2026-07-15-performance-scale.json
```

Focused result: 7 tests passed in 10.056 seconds. The focused suite computes and
asserts all three published default fixture identities, verifies closed-manifest
coverage, and exercises the quick gate. The final default report passed all 35
checks, including the three pinned identities.

## Residual boundaries

- The one-shot external process probes include Python startup/import, service
  construction, one Cards read, JSON output, and process exit. They are not a
  server time-to-listening/readiness or interactive-launch marker, and they do
  not flush operating-system caches or simulate a cold reboot.
- The backend catalog uses the largest currently valid `C01`–`C99` closure.
  It does not prove a 200-Card backend contract.
- The history lane measures 5,000 individual durable transactions. Concurrent
  writers, bulk-import UX, cancellation, and progress feedback are not measured.
- Peer measurements stop at the isolated local snapshot cache. They do not
  measure discovery, transport, Hypercore replication, hostile peers, media,
  latency, or packet loss.
- Headless Chrome measures application model work, real DOM creation, CSS style,
  and forced layout. It does not measure paint frames, GPU traces, input latency,
  assistive technology, mobile hardware, Safari, Firefox, or a human session.
- No measurement establishes teaching effectiveness, language truth, cultural
  authority, Card review quality, or production capacity.
