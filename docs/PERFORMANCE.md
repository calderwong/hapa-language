# Prototype 0.1 performance contract

Status: release gate
Contract version: `hapa.language.performance-report.v1`
Last measured: 2026-07-15
Release evidence: [2026-07-15 performance and scale audit](audits/2026-07-15-performance-scale.md) · [canonical JSON report](audits/2026-07-15-performance-scale.json)

## What this contract means

Hapa Language keeps a bounded engineering regression contract for startup,
catalog loading, append-only history, projection rebuild, local peer-snapshot
custody, storage growth, and browser model/render ordering. The default profile
is a **synthetic Prototype 0.1 workload on one developer workstation**. It is
not a production service-level objective, capacity plan, user-experience study,
pedagogical result, community validation, or internet-peer measurement.

The performance gate follows the same truth rules as the product:

- a synthetic Card is never linguistic evidence or accepted teaching content;
- a local verified peer-snapshot fixture is not a network sync claim;
- an event digest proves the benchmark bytes, not the truth of a Claim;
- browser model and DOM timing do not imply a particular person's experience;
- a budget failure is reported as a failure and must not be relabeled healthy.

No optimization is justified only by a microbenchmark. A failing budget must be
reproduced, its user or operator consequence identified, and any proposed change
checked against privacy, custody, ordering, and replay invariants.

## Default dataset

| Lane | Deterministic shape | Boundary |
| --- | --- | --- |
| One-shot process probe | 7 fresh-state processes, 7 existing-state process reopens, 31 in-process reads over the committed 10-Card catalog | External wall time includes Python creation/import, service construction, one `cards()` read, JSON output, and process exit; it is not a time-to-ready/listening marker; OS filesystem caches are uncontrolled |
| Closed catalog | 99 Cards, 5 fresh-state process loads, 10 warm listing reads | Identity-rewritten clones of the ten committed candidate shapes; `C01`–`C99` is the current closed recommendation identity grammar |
| Private history | 5,000 events in one private feed; 5,000 distinct projections; 512-byte synthetic state field | Fixture creation is outside append timing; every append includes validation, transaction, projection, and connection |
| Peer snapshots | 100 sequential replica versions with 25 objects each (2,500 object instances) | Isolated local cache; no network, discovery, remote peer, media bytes, or public-feed append |
| Browser | 1,000 Cards, 1,000 review rows, 1,000 observed dimension rows; 21 model and 9 render samples | Reverse input proves model sort and render order contracts independently |

Why 99 backend Cards rather than 200: the current closed recommendation
catalog intentionally accepts only `C\d{2}` identities and paths. The harness
exercises the largest valid closed catalog instead of silently weakening that
contract. The browser probe separately exercises 1,000 returned Card rows.

## Release budgets

All timing budgets are milliseconds. Storage budgets are exact bytes.

| Metric | Maximum |
| --- | ---: |
| Fresh-state one-shot Python process + service init + Cards read/output/exit, p95 | 500 ms |
| Existing-state one-shot Python process + service init + Cards read/output/exit, p95 | 500 ms |
| Warm `cards()` read, p95 | 10 ms |
| Warm readiness read, p95 | 50 ms |
| 99-Card closed-catalog process load, p95 | 2,000 ms |
| 99-Card warm listing read, p95 | 25 ms |
| Private event append, p95 | 15 ms |
| 5,000 private appends, total | 60,000 ms |
| 5,000-projection rebuild | 2,000 ms |
| 5,000-event chain verification | 2,000 ms |
| Private-history state-root footprint | 64 MiB |
| Peer-snapshot store, p95 | 100 ms |
| 100 peer-snapshot stores, total | 10,000 ms |
| Peer-snapshot list | 500 ms |
| Peer-snapshot detail read | 100 ms |
| Peer-snapshot verify command | 100 ms |
| Peer-snapshot cache footprint | 32 MiB |
| Node browser-model build, p95 | 200 ms |
| Node application-render function, p95 | 100 ms |
| Headless-Chrome DOM/CSS/layout render, p95 | 500 ms |
| Headless-Chrome explicit forced-layout probe | 250 ms |

The Chrome gate also requires a complete marker, correct ordering, the expected
Card count, and nonzero layout width and height. A hidden DOM cannot pass as a
rendered layout.

## Harness and fixtures

- `benchmarks/fixtures.py` creates the deterministic catalog, private event
  chain, and peer-snapshot shapes. Pinned fixture digests make accidental drift
  visible in tests.
- `benchmarks/browser_benchmark.mjs` executes the real `HapaPortfolio.build`
  model and the application's real `renderCards` function twice: once with a
  small in-memory DOM for stable ordering regression, and once in headless
  Chrome with the production HTML and CSS, a visible Atlas, actual DOM nodes,
  and forced layout.
- `benchmarks/run_performance.py` creates isolated temporary state, runs every
  lane, evaluates budgets and invariants, emits canonical JSON, then removes all
  generated data.
- `tests/test_performance_contract.py` pins fixture digests and shapes, proves
  the closed catalog loads, checks browser ordering/nonzero geometry, and runs
  the quick profile against the same release budgets.

The report includes `ok`, `run_id`, `steps_results`, durations, errors,
resources, budgets, checks, datasets, provenance, and a closed byte manifest.
The manifest hashes all regular source files under `benchmarks/`, every recursive
Python module under `hapa_language/`, all `schemas/` and `data/` files, and the
three consumed web assets. It records each path, byte count, SHA-256, the entry
count, total bytes, selection contract, and one canonical tree digest. A dirty
worktree is disclosed but is not used as byte provenance. Temporary benchmark
state never enters the repository or the user's normal Hapa Language state
root.

## Run it

From the repository root:

```sh
python3 -m unittest tests.test_performance_contract -v
python3 benchmarks/run_performance.py --profile quick --pretty
python3 benchmarks/run_performance.py --profile default --pretty
```

The release retains the compact, sorted-key output as
[`docs/audits/2026-07-15-performance-scale.json`](audits/2026-07-15-performance-scale.json).
Its SHA-256 is
`ce8ba8023b871675bee41595215176ec0c633f34e8e2b7ef2feeb411d75f38b2`.
Verify it with `shasum -a 256`; the dated Markdown audit records the same value.

Validate the JavaScript probe independently:

```sh
node --check benchmarks/browser_benchmark.mjs
node benchmarks/browser_benchmark.mjs \
  --cards 1000 \
  --model-iterations 21 \
  --render-iterations 9
```

Set `HAPA_CHROME_PATH` when Chrome or Chromium is not in a recognized default
location. If no browser is found, the report truthfully returns
`chrome.status=unavailable` and the real-browser release gate fails.

The headless Chrome shell is capped at four seconds because Chrome 150 on the
measured macOS host retained output pipes after emitting a complete DOM dump.
In-page measurements are accepted only when the complete base64 DOM marker is
present. The report records whether that shell cap terminated the process.

## Reading results

- Compare p50 for the common path and p95 for repeated-tail behavior. A small
  sample is still only a regression signal.
- The fresh-state external probe creates a new runtime root; the existing-state
  external probe reopens one root in a new interpreter. Both include process
  creation/import, service construction, one Cards read, JSON output, and
  process exit. They do not measure server bind/readiness or interactive launch.
  Warm reads reuse one service.
- Storage size includes SQLite database, WAL/SHM sidecars when present, and peer
  cache object files. The largest files are named in the JSON report.
- Resource RSS values are process high-water marks. The child value is the
  operating system's aggregate for completed probes, not steady-state browser
  or service memory.
- The 5,000-event total models individual durable appends. It is not evidence
  that a foreground bulk import can omit progress, cancellation, or recovery
  feedback.

## Residual limits

The harness does not measure cold hardware reboot/cache state, battery or
thermal throttling, low-memory pressure, concurrent writers, hostile inputs,
network transfer, Hypercore discovery, public internet peers, media payloads,
screen paint frames, GPU traces, assistive technologies, touch interaction,
long sessions, or production telemetry. Browser work is headless Chrome at one
default viewport; Safari, Firefox, mobile hardware, and real interaction remain
separate compatibility and accessibility gates.

The 99-Card backend result does not authorize expanding the product catalog
without review quality, evidence, licensing, and community processes. The
1,000-Card browser result does not claim that presenting 1,000 Cards at once is
good information architecture.
