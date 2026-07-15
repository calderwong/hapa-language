# Hypercore adapter integration contract

Status: application-core coordinator and protected API/JSON CLI wiring
implemented; sidecar source and lockfile ship in the wheel, while browser peer
transfer controls and platform-specific Node dependencies remain unavailable

The low-level feed and replication protocol is documented in
[PEER_SYNC.md](PEER_SYNC.md).  This document defines how the application core
may expose that protocol without overstating runtime availability or public
custody.

## Shared-core boundary

`PeerSyncRuntime` owns all adapter calls.  HTTP, JSON CLI, smoke, and future UI
code must call service methods backed by this coordinator; they must not invoke
`HypercoreSidecar` directly.

The service integration should create the coordinator with the application
state root and `Storage`.  Default construction is lazy and truthful: it does
not run doctor, install dependencies, initialize identity, or create a feed.
An explicit disabled adapter remains available for deterministic tests.

The intended shared service actions are:

| Action | Mutates feed/replica state | Public acknowledgement effect |
| --- | ---: | --- |
| `status` | no | reports stored evidence only |
| `doctor` | no | none |
| `init` | yes, origin declaration | none |
| `catalog` | no in the current coordinator | none; selection metadata only |
| `select` | yes, sparse replica | none |
| `append` | yes, origin event | returns feed receipt; does not record SQLite acknowledgement |
| `verify` | no | none |
| `inspect` | no | none |
| `push` | yes | acknowledges only after verified receipt is accepted by SQLite |
| `pull` | yes, sparse replica | never acknowledges origin publication |

The coordinator and Node adapter also register the `lineage` feed type. Its
only accepted application block is a signed
`peer.artifact_lineage.published` event whose payload is
`hapa.language.artifact-lineage.v1` / `artifact_lineage`. The payload is a
minimized receipt, not an artifact body. `append`, `push`, `inspect`, `verify`,
`select`, and `pull` retain their existing custody semantics for this feed type.
The Node append boundary validates the exact nested action, ArtifactRefs,
request/receipt digests, envelope-to-origin bindings, terminal tombstone, and
presentation allowlist. Lineage v1 extensions must be exactly empty. Actor,
Card, Artifact, action, compensation, and section identities use the exact
bounded opaque ASCII-token predicate shared with Python and the schema. Scope
list values instead use the shared bounded public-label predicate: it rejects
blank-only text, C0/C1 controls, and unpaired surrogates but deliberately remains
a human-readable public publication channel. The event ID
derives from the receipt digest, the envelope timestamp equals the action
timestamp, and ArtifactRef sets arrive in canonical order; a freshly signed but
non-exact lineage payload is still rejected. Lineage-v1
`actor_pseudonym`/`correlation_id`/`causation_id` are null-only; metadata belongs
in typed, minimized receipt fields rather than arbitrary envelope strings.
Canary/prohibited-key scanning closes known structural channels; it cannot infer
semantic privacy in an allowed scope label or opaque token, so registry authority
and explicit publication review remain required.

`catalog` publication remains a typed orchestration to add later. Until
signing, catalog-entry construction, origin append,
and SQLite receipt custody are wired together, no surface may label catalog
publication available.

## Request rules

- Unknown fields fail before invoking Node.
- Feed inspection and verification accept exactly one of `feed_id` or
  `feed_key`.
- Origin append accepts a feed identity and signed public event.  It cannot
  record a publication acknowledgement.
- Origin push accepts a stored `event_id` plus optional expected feed identity,
  type, and public declaration metadata.  It never accepts a raw event or
  receipt from the caller.
- Select/pull accepts literal-loopback host, port, and one unique request per
  feed key.  Block expectations contain only index, event identity, and digest.
- Every input and returned public block is recursively checked for prohibited
  learner fields and private canaries.

## Truth states

Adapter runtime and public custody are separate facts.  A response can report a
currently unavailable runtime while retaining an already stored historical
acknowledgement.  With no receipt, dependency installation alone never advances
custody.

| Evidence | Runtime status | Custody state |
| --- | --- | --- |
| disabled/missing script/runtime | `unavailable` | unchanged |
| protocol/version mismatch | `degraded` | unchanged |
| healthy adapter, no intent | `available` | `idle` or `local-only` |
| pending SQLite intent | `pending` when runtime is available | `local-unacknowledged` |
| exact verified append receipt stored by SQLite | `acknowledged` when runtime is available | `acknowledged` |
| sparse replica receipt | `complete` or `partial` transfer | unchanged |

Diagnostic responses use fixed reason codes.  Process stderr, exception text,
state paths, script paths, raw sidecar details, private values, and canaries are
never adapter output.

`available` also requires the sidecar to affirm the four capabilities used by
this contract: real Hypercore storage, sparse blocks, catalog/bundle cores, and
loopback serving. Autobase and Hyperbee remain reported optional features and
do not gate this coordinator. Transfer results are rebuilt from an allowlisted
shape only after top-level status, selected/local feed identities, block-state
partitions, ancestry/media gaps, and every receipt-to-selection relationship
agree.

## Surface contract

The service provides `sync_status`, `sync_doctor`, `sync_init`,
`sync_catalog`, `sync_select`, `sync_append`, `sync_verify`, `sync_inspect`,
`sync_push`, and `sync_pull`, translating `SyncRuntimeError` to its existing
stable `ServiceError` form. Status, capabilities, route inventory, API, and CLI
derive from those same methods.

Protected API diagnostics remain callable when unavailable. Origin and replica
writes use a persisted operation/key/request-digest record, so same-key replay
is safe and same-key/different-command is rejected. The JSON CLI exposes the
same actions, IDs, receipts, truth states, and errors.
Local readiness and the canonical smoke result remain successful when peer sync
is truthfully optional/unavailable; an available sidecar should be exercised
only in isolated temporary state with no ambient network.

The wheel packages the sidecar source, identity helper, package manifest, and
pinned lockfile. It deliberately excludes platform-specific `node_modules`; an
operator-controlled `npm ci` is still required before the installed runtime can
become available. API/CLI availability is separate from browser UI support; no
browser peer-transfer controls are claimed.

See [ADR 0007](adr/0007-hypercore-runtime-coordinator.md) for the decision and
receipt transaction.
