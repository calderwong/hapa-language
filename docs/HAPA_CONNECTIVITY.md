# Hapa connectivity

Status: verified local core with optional integrations  
Reviewed: 2026-07-15  
Runtime owner: `hapa-language-node`

Hapa Language is useful as a local application without another Hapa process.
Connectivity never upgrades candidate content, learner observations, a
signature, or a replica transfer into cultural or pedagogical truth.

## Connection matrix

| From → to | Transport and authority | Record owner | Consumer | Current status | Failure truth |
| --- | --- | --- | --- | --- | --- |
| Browser UI → application core | same-origin HTTP; automatic empty-body session create/resume; HTTP-only cookie and page-memory CSRF | Hapa Language core | local learner or curator | `verified` | invalid first-party metadata, unauthorized, offline, loading, stale, partial, conflicted, and retry states are visible |
| JSON CLI → application core | in-process Python adapter; deterministic JSON | Hapa Language core | operator or agent | `verified` | non-zero exit with machine-readable error |
| Loopback API → application core | literal-loopback HTTP; public health; bearer or same-origin session for protected routes | Hapa Language core | browser, operator, or local agent | `verified` | non-loopback bind and invalid authority fail closed |
| Documentation reader → packaged docs/schemas | allowlisted same-origin reads plus SHA-256 manifest verification | installed Hapa Language package | human or agent | `verified` | missing, changed, traversal, and unlisted assets fail closed |
| Core → private SQLite | local transaction and append-only private event ledger | local operator through Hapa Language | learning projections | `verified` | unavailable storage degrades readiness; private rows never become public by changing a flag |
| Core → public SQLite outbox | signed event plus durable local intent | Hapa Language origin | optional publication runtime | `verified` local queue | intent is `local_unacknowledged`, never peer custody |
| Core → Node sidecar | local JSON subprocess; pinned protocol and dependencies | Hapa Language origin identity/feed storage | Hypercore coordinator | `verified_bounded` | missing runtime/script/dependencies is `unavailable`; protocol or version mismatch is `degraded` |
| Sidecar → selected Hypercore peers | literal-loopback Noise/Hypercore selection and sparse transfer | each origin owns its feed; replicas remain observations | explicitly selected peers | `verified_bounded` local two-peer engineering scope | partial blocks/media/ancestry stay partial; pull never acknowledges local publication |
| Operator-provided bytes → peer-snapshot recovery | isolated snapshot store and deterministic CAS workflow | local recovery store | recovery workbench | `verified` | remote ingestion is unavailable; invalid bytes are unverified or quarantined and never reach learner/public ledgers |
| Hapa Language → Overwind | deterministic offline event package plus separately imported exact receipt; no live transport client | Hapa Language retains native authoring and local outbox custody | operator-mediated Card-plane handoff | `offline_export_and_strict_operator_attested_receipt_import` | staging/download never claim delivery; imported shape/bindings are verified, but producer identity and actual Postgres durability are not cryptographically verified |
| Hapa Language → Anvil | local required-path evaluator over the reviewed contract; no endpoint call | Hapa Language retains Card custody | validation-only report embedded in export | `offline_validation_only` | `forge`, `apply`, and `live_call` are false; absence cannot block authoring or promote a candidate |
| Hapa Language → front door/telemetry | reviewed source manifest and flow registration; no app-owned mutation of derived runtime health | front door and telemetry own their derived inventories | ecosystem discovery | `registered_static_inventory` | local app remains usable; maps must not turn static registration into live health |
| Hapa Language → Wiki/Second Brain | reviewed, sanitized writeback performed by separate authorized flows | Wiki owns canon; Second Brain owns retrieval/lineage records | humans and agents | `derived_not_runtime_dependency` | stale retrieval cannot override source, live endpoints, or board evidence |

## Runtime and custody are independent

| Evidence | Local application | Peer runtime | Publication custody |
| --- | --- | --- | --- |
| Sidecar or Node dependencies absent | ready for Cards, lessons, practice, governance, backup, and recovery | `unavailable` | unchanged; a queued intent remains `local_unacknowledged` |
| Sidecar protocol/dependency mismatch | locally ready | `degraded` | unchanged |
| Runtime healthy, no intent | locally ready | `available` | `idle` or local-only |
| Signed SQLite intent exists | locally ready | available, degraded, or unavailable independently | `local_unacknowledged`; queue remains available |
| Exact origin feed/block/event/digest receipt is stored | locally ready | current runtime may still later be unavailable | `acknowledged` historical origin fact |
| Sparse replica transfer has gaps | locally ready | `partial` | origin acknowledgement unchanged |
| No Card-plane spool exists | locally ready; status/export/dry-run write nothing | Hypercore fact unchanged | `local_unacknowledged`; deterministic preview only |
| Card-plane events staged locally | locally ready | Hypercore fact unchanged | `local_unacknowledged`; no Overwind delivery attempted |
| Exact operator-attested result declaring durable Overwind/Postgres acceptance imported for every current revision | locally ready | Hypercore fact unchanged | Card-plane outer truth is `acknowledged`; receipt producer/durability authenticity remains unverified offline |

The Card-plane spool is an origin outbox, not an Overwind cache. `local_stale`
means committed origin content changed after staging; it does not describe a
subscriber cache. Hapa Language has no Overwind read cache and makes no
stale-subscriber claim. See [CARD_PLANE.md](CARD_PLANE.md).

## Discovery and scale boundary

The manifest identifies the node, port, launch commands, capabilities, docs,
and declared exceptions. The front door and registry own resolved local paths
and launch inventory; the repository uses `.` instead of embedding one
workstation path. Internet discovery, NAT traversal, hostile-peer resistance,
and production network scale are not claimed.
