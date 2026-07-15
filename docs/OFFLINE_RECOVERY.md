# Offline recovery center

Status: Stage 2 deterministic domain and storage projection complete; protected
service/API/CLI/browser wiring is Stage 3.

## Boundary

The recovery center is a view and local workflow adapter over
`PeerSnapshotStore`. It does not discover peers, initialize or select a sync
runtime, pull feeds, alter a learner ledger, seed recommendations, create a
publication intent, or claim a peer acknowledgement.

Its offline claim is intentionally narrow:

- canonical bytes already committed below `STATE_ROOT/peer-snapshots` can be
  inspected without a network;
- each read validates the immutable object digest, canonical JSON, snapshot
  shape, and deterministic analysis;
- no service worker, installable PWA, background sync, or residentless browser
  operation is claimed;
- `navigator.onLine` is not an input to the recovery domain.

The peer cache remains separate from the private/public event ledgers. A
discard action changes local recovery workflow state but retains immutable
content-addressed bytes. A materialize action marks an already locally verified
ready snapshot as materialized in the peer cache; it does not insert peer bytes
into an origin ledger or publish anything.

## Five independent supplied facts

Every status/detail call requires the closed
`hapa.language.recovery-context.v1` object:

```json
{
  "schema_version": "hapa.language.recovery-context.v1",
  "network": {"status": "unknown", "source": "caller_supplied"},
  "resident": {"status": "unknown", "source": "caller_supplied"},
  "peer": {"status": "unknown", "source": "caller_supplied"},
  "publication_intent": {"status": "unknown", "source": "caller_supplied"},
  "peer_acknowledgement": {"status": "unknown", "source": "caller_supplied"}
}
```

The enums are independent:

| Fact | Values | What it does not imply |
| --- | --- | --- |
| `network` | `available`, `unavailable`, `unknown` | resident availability, peer reachability, or acknowledgement |
| `resident` | `available`, `unavailable`, `unknown` | network or peer availability |
| `peer` | `reachable`, `unreachable`, `unknown` | a feed transfer or acknowledgement |
| `publication_intent` | `none`, `recorded`, `unknown` | network transmission or peer custody |
| `peer_acknowledgement` | `none`, `acknowledged`, `unknown` | publication truth beyond the supplied verified receipt |

Every fact carries `source: caller_supplied`; the domain never upgrades one
fact from another. `publication_intent: none` with
`peer_acknowledgement: acknowledged` is rejected as contradictory. The helper
`unknown_recovery_context()` is the safe fallback when a caller lacks a fact.

`external_retry_readiness.all_supplied_ready` is true only when all three
runtime facts are explicitly `network.available`, `resident.available`, and
`peer.reachable`. It remains a capability display, not proof that a retry ran.

## Deterministic states

Each retained snapshot projects to exactly one primary state. Underlying
conditions remain in the ordered `conditions` array and exact digest labels,
including when `discarded` or `materialized` is primary.

| Primary state | Exact condition |
| --- | --- |
| `ready` | verified custody, no ancestry gap, no required-media gap, and at most one head |
| `unverified` | immutable custody says `unverified` |
| `quarantined` | immutable custody says `quarantined` |
| `partial-gap` | at least one exact missing parent digest |
| `partial-media` | at least one exact missing required-media digest and no higher-priority gap |
| `conflict` | more than one exact retained head and no higher-priority gap/media state |
| `discarded` | local recovery state is discarded; immutable bytes remain retained |
| `materialized` | a ready, verified snapshot has local materialized state |

Primary precedence is `discarded`, `materialized`, `quarantined`, `unverified`,
`partial-gap`, `partial-media`, `conflict`, then `ready`. This does not erase
conditions. A discarded unverified snapshot with a gap, missing media, and two
heads reports all five conditions and all exact labels.

Every recovery record distinguishes:

- `local_committed_bytes: present` — content-addressed bytes exist locally;
- `byte_integrity: validated_on_this_read` — the current read revalidated
  canonical bytes and analysis;
- `custody_verification` — immutable peer custody claim;
- `local_verification` — the stronger local trust decision, possible only for
  `ready` bytes with verified custody;
- `materialized_reconstruction` — local peer-cache reconstruction state;
- caller-supplied `publication_intent` and `peer_acknowledgement`.

These are separate facts. “Downloaded,” “stored,” “verified,” “materialized,”
“published,” and “acknowledged” are never synonyms.

### Exact labels and retained utility

Gap, missing-media, head, and rebase-target labels contain their complete
lowercase SHA-256 digest. Partial, conflicting, unverified, quarantined, and
discarded records remain `retained_local_record: true` and `inspectable: true`.
The view never silently removes an unusable or disputed record.

Rebase is eligible only when the center can name a distinct non-discarded
snapshot for the same replica. Its action projection carries every exact target
digest and replica version. The Stage 1 store has no read-only operation-list
surface, so retry is conservatively `eligible: false` with
`requires_prior_operation: true`. A caller may build retry only when it already
holds the exact prior operation ID from an earlier dispatch receipt.

## Commands and effects

The builder and validator accept exactly five peer-cache commands:

| Command | Required reference | Local effect |
| --- | --- | --- |
| `verify` | snapshot digest | marks local verification only after ready bytes and verified custody |
| `materialize` | snapshot digest | marks an already verified ready snapshot materialized |
| `retry` | exact prior peer-operation ID | records a local retry operation; no network attempt |
| `rebase` | source and distinct retained target digests | records the target relationship; no merge or sync |
| `discard` | snapshot digest | marks local workflow state discarded; deletes no object |

Every command includes `schema_version`, operation, idempotency key, replica ID,
and `expected_replica_version`. Commands use
`hapa.language.peer-snapshot-command.v1` so `RecoveryCenter.dispatch` can pass
the validated object directly to the isolated store. Unknown fields and sync,
publication, recommendation, or learner operations fail closed.

Dispatch receipts explicitly report:

```json
{
  "peer_snapshot_command_recorded": true,
  "sync_started": false,
  "network_attempted": false,
  "recommendations_changed": false,
  "learner_ledger_changed": false,
  "publication_intent_changed": false,
  "peer_acknowledgement_changed": false
}
```

On an idempotent replay, `peer_snapshot_command_recorded` is false because the
existing receipt is returned. The field deliberately does not claim that a
workflow value changed: a newly keyed verify of an already verified snapshot
can record a command without changing that value.

`replica_version_conflict` is retryable only after refreshing the replica view.
`idempotency_conflict`, `snapshot_not_verifiable`, `snapshot_not_verified`, and
`snapshot_discarded` are not described as transient network failures. Minimized
error payloads say every external effect is false.

## Closed schemas

The Draft 2020-12 contracts are:

- `schemas/recovery-context.schema.json`
- `schemas/recovery-command.schema.json`
- `schemas/recovery-record.schema.json`
- `schemas/recovery-status.schema.json`
- `schemas/recovery-dispatch.schema.json`
- `schemas/recovery-error.schema.json`

Runtime validation remains authoritative for relational rules such as distinct
rebase digests, context contradictions, deterministic ordering, content digest
derivation, compare-and-swap, and idempotency replay.

## Stage 3 wiring contract

Stage 3 should create one `PeerSnapshotStore(state_root)` and one
`RecoveryCenter(peer_snapshot_store)` inside the service. Do not give the center
the event `Storage`, recommendation engine, sync runtime, signer, or publication
outbox. Assemble the recovery context outside the domain from independently
verified resident probes and publication receipts.

The protected adapters should map as follows:

| Surface | Domain call | Mutation |
| --- | --- | ---: |
| `GET /v1/sync/recovery` | `center.status(context=context)` | no |
| `GET /v1/sync/snapshots` | records from the same status projection | no |
| `GET /v1/sync/snapshots/{digest}` | `center.detail(digest, context=context)` | no |
| `POST /v1/sync/snapshots/verify` | build `verify`, then `center.dispatch(command)` | peer cache only |
| `POST /v1/sync/materialize` | build `materialize`, then dispatch | peer cache only |
| `POST /v1/sync/recovery/retry` | build `retry` from an exact prior operation ID, then dispatch | peer cache only; no transfer |
| `POST /v1/sync/recovery/rebase` | build `rebase` from an exposed exact target, then dispatch | peer cache only |
| `POST /v1/sync/recovery/discard` | build `discard`, then dispatch | peer cache only; bytes retained |

API commands must take `Idempotency-Key` from the protected request boundary;
the body must not override it. Unsafe browser methods require the existing
exact-origin CSRF contract. CLI commands should call the same service methods
and return the same domain object; they must not duplicate state logic.

Suggested HTTP mapping:

| Code | HTTP status |
| --- | ---: |
| context/command schema or field error | 400 |
| `snapshot_not_found` / `operation_not_found` | 404 |
| idempotency, replica CAS, not-verifiable, not-verified, discarded | 409 |
| owned cache corruption/unsafe path | 503 |

The browser recovery center should render the returned primary state,
conditions, truth dimensions, and exact labels. It must keep network, resident,
peer, publication intent, and acknowledgement indicators separate. “Retry”
must remain disabled until an exact prior operation is available; “Rebase” must
remain disabled until the response names a target. No browser-only fallback may
claim residentless offline operation or use `navigator.onLine` as custody,
peer, or acknowledgement evidence.

An actual sync transfer remains an explicit call to the existing sync surface.
It must never be hidden inside `RecoveryCenter.dispatch`. After any external
transfer, Stage 3 must construct and commit a new versioned peer snapshot with
the store's compare-and-swap contract, refresh supplied facts, and re-read the
recovery projection.

## Verification evidence

Focused tests prove:

- all eight primary states and combined discarded conditions;
- exact gap, media, head, and rebase-target labels;
- byte-for-byte nonmutation of the peer tree for status/detail reads;
- no changes to supplied learner/public/recommendation sentinels;
- stable projection bytes across restart and replica arrival order;
- one-key replay, changed-payload conflict, stale replica CAS, and minimized
  truth-labeled errors;
- independent capability facts with no acknowledgement inference;
- conservative retry/rebase eligibility and closed schemas.
