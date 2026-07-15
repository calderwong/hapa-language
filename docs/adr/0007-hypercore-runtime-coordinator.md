# ADR 0007 — Hypercore runtime coordinator and receipt custody

Status: accepted and integrated for service/API/JSON CLI
Date: 2026-07-15

## Context

ADR 0003 selected a real app-local Hypercore sidecar, but the application
service still reports peer sync as unavailable and does not own a runtime
adapter.  Calling the sidecar independently from HTTP and CLI code would break
the one-core feature spine, duplicate validation, and make it possible for one
surface to overstate publication.

SQLite public events and publication intents are local custody only.  A pending
intent cannot become acknowledged because an adapter exists, a feed was
initialized, or peer bytes were downloaded.  Only the origin feed's exact
append receipt can cross that boundary.

## Decision

`hapa_language.sync_runtime.PeerSyncRuntime` is the application-core
coordinator for Hypercore actions.  It is constructed with the application
state root and storage.  Its default adapter is a lazy
`HypercoreSidecar(state_root)` client; explicitly passing `None` disables the
optional runtime for a test or deployment.  Construction invokes no process,
creates no feed, and does not make local readiness depend on Node.

The coordinator exposes one dispatch contract and direct methods for:

- `status` and `doctor` diagnostics;
- `init`, `append`, `inspect`, and `verify` origin/feed operations;
- `catalog` validation and deterministic sparse-selection planning;
- `select` and `pull` sparse peer transfer;
- `push` of an existing pending SQLite publication intent.

Every command has an exact field allowlist and a recursive public-data scan.
The 0.1 transfer boundary accepts only literal `127.0.0.1` or `::1` peers.
Arbitrary outbound hosts remain deferred until there is an explicit network
authority and abuse policy.

Adapter exceptions, process stderr, filesystem paths, and error details do not
cross the coordinator.  Callers receive `SyncRuntimeError` with a stable code,
fixed safe message, and HTTP-compatible status.  Diagnostic unavailability is
a truthful result rather than a local-application failure.

Runtime availability requires the locked protocol and dependency versions,
supported Node runtime, and affirmative real-Hypercore, sparse-block,
catalog/bundle-core, and loopback-serve feature flags. Optional Autobase and
Hyperbee flags are informational. Sparse-transfer responses are treated as
untrusted input: the coordinator reconstructs a minimal response only after
validating status consistency, selected and local feed keys, block partitions,
missing ancestry/media, and exact receipt correspondence.

### Origin push transaction

`push` accepts an event identity, not a caller-provided event or receipt.  It:

1. loads the exact signed event from the public SQLite partition;
2. requires an existing pending publication intent;
3. derives the feed type from the event's exact catalog/bundle/media contract;
4. idempotently initializes the matching origin feed;
5. appends the stored event;
6. validates the immutable receipt identity, digest, feed key, block position,
   and historical `feed_length == block_index + 1`;
7. runs feed verification and requires that exact block to be verified; and
8. calls `Storage.acknowledge_publication` with that receipt.

The result says `acknowledged: true` only after step 8 succeeds.  A crash after
the Hypercore append and before SQLite acknowledgement is recoverable: the next
push gets the same historical sidecar receipt and completes step 8 without a
second append.

`append` returns a real verified feed receipt but deliberately does not mutate
SQLite publication custody.  `pull` and `select` may return verified transfer
receipts, but they always say `acknowledged: false` and
`publication_state: unchanged`; a replica download is not an origin
publication acknowledgement.

### Catalog and trust boundary

`catalog` validates content digests, filters selectors deterministically, and
groups expected event identities/digests into one sparse request per feed key.
A supplied event is labelled `unverified_selection_preview`.  A catalog read
from a local feed must first pass sidecar verification and is labelled
`cryptographically_verified_not_projected`.  Neither label grants key trust or
projects knowledge.  Trusted reconstruction still requires an explicit
key-pinned `PeerTrustPolicy` through the existing reconstruction boundary.

## Consequences

- Service, API, and CLI can share one result/error contract instead of invoking
  Node independently.
- Local Cards, lessons, practice, backup, and restore remain usable when the
  sidecar or dependencies are absent.
- Hypercore process startup remains short-lived per command; a persistent
  process lifecycle is not introduced.
- Direct feed actions are an operator surface and must remain protected when
  routed over HTTP.
- The coordinator does not solve package inclusion.  Installed-artifact tests
  must still prove that the sidecar and locked Node dependencies are present;
  otherwise runtime status must remain `unavailable`.
- Service/API/CLI integration must preserve real idempotency semantics.  Merely
  requiring an idempotency header without recording its canonical request
  digest is insufficient.

## Rejected alternatives

- Treating a JSON export as peer sync: no Hypercore receipt or sparse proof.
- Letting each adapter call the sidecar: divergent validation and truth states.
- Acknowledging from a caller-supplied receipt: permits fabricated publication.
- Acknowledging pull receipts: confuses replica transfer with origin custody.
- Eager doctor/feed initialization in the service constructor: makes optional
  dependencies interfere with local startup and mutates state on reads.
- Arbitrary peer hosts in 0.1: creates an authenticated-browser SSRF surface
  beyond the tested loopback transport.

## Verification

The isolated runtime gate covers lazy construction, available/unavailable
diagnostics, required-feature truth, sanitized failures, exact request
contracts, idempotent init/append, inspect/verify, recursive privacy denial,
deterministic catalog selection, verified push acknowledgement,
rejected/unverified receipts, adversarial transfer-response splices, and
pull-without-publication-acknowledgement.
