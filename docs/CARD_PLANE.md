# Universal Hapa Card-plane boundary

Status: implemented offline handoff and strict receipt import
Reviewed: 2026-07-15
Origin owner: `hapa-language-node`
Board card: `hlang-card-plane`

Hapa Language can now normalize its ten committed candidate Meaning Cards into
Universal Hapa Card envelopes and immutable origin events, validate those
envelopes against a bounded Anvil-style standard, stage the events in a
dedicated local outbox, and build a deterministic offline Overwind handoff
package. It does not contact Anvil, Overwind, a network socket, or another
process. Hapa Language remains the native author and source of record.

## Non-negotiable invariants

- Every Universal Card ID is derived from `hapa-language-node` plus the
  committed native Card ID. Legacy global IDs remain aliases.
- Authoritative content preserves the committed Card, graph, Claims, and exact
  referenced sources. Inspectable UI dimensions remain labelled derived.
- Export never promotes a candidate to `accepted_for_teaching` and never claims
  community, cultural, subscriber, or pedagogical authority.
- Anvil evaluation is local, validation-only, reversible, and source-preserving:
  `forge`, `apply`, and `live_call` are always false.
- Overwind handoff is an offline package containing the exact event batch body.
  There is no URL, bearer token, socket, HTTP client, subprocess, or automatic
  retry path in the Card-plane implementation.
- Staging is local SQLite custody. It is not delivery, sync, publication, or an
  Overwind acknowledgement.
- Only an operator-imported receipt with the exact accepted shape and declared
  `durable: true` Postgres bindings may advance one event to `acknowledged`.
  This offline runtime does not cryptographically authenticate the producer or
  independently prove durability.

## Contracts and pinned upstream basis

The distributed canonical schemas are byte-for-byte copies from Overwind commit
`bb757bbd50bf67203bc6916483e5473bba55612e`:

| Contract | Schema | SHA-256 |
| --- | --- | --- |
| Universal envelope | `schemas/hapa-card-envelope.schema.json` | `0b8e86451dea05f4665eea4d2437dcae90f52e77cfbd7499651bd329e1d66422` |
| Immutable event | `schemas/hapa-card-event.schema.json` | `c687817dee55d4364aac983d09e2c15a9aeb3a8f1319b3b7b0b424b9d710c398` |

The validation-only evaluator mirrors the required-path, minimum-length, and
minimum-items behavior reviewed at Anvil commit
`8b4478754c65f6807cfe304fc8632bf9ce8343be`. It embeds the applied standard and
per-requirement gaps in the export. It never calls Anvil CRUD, evaluation,
forge, or apply routes.

Application wrappers are described by:

- `schemas/card-plane-export.schema.json`;
- `schemas/card-plane-status.schema.json`;
- `schemas/anvil-validation-report.schema.json`;
- `schemas/card-plane-receipt.schema.json`.

The Python validators are intentionally stricter than generic JSON Schema
alone: they close unknown fields, recalculate content/event/member/report/package
digests, recover deterministic identities, verify causal revision chains, and
enforce origin custody.

## Deterministic package

`GET /v1/card-plane/export` and `hapa-language card-plane export` build the same
package from committed content plus current local Card-plane history. Cards sort
by candidate code and Card ID. Events sort by origin sequence and event ID.
Timestamps come from committed provenance, never wall-clock export time. IDs and
all digests are content-derived. Repeated exports from equivalent state have
identical canonical JSON bytes and the same `package_id`.

Validation pins both the exact C01–C10 membership and each committed
source-content digest. A coherently resealed package that changes embedded
Card, Claim, graph, or source authority is not a valid Hapa Language export;
source changes require an explicit catalog-lock revision in the application.

The package contains:

1. origin custody and candidate truth;
2. one envelope/event/member-digest record per Card;
3. the full validation-only Anvil report;
4. an offline Overwind `POST /v1/cards/events/batch` request description with
   exact `application/json` content type, event-ID-plus-event-digest
   idempotency semantics, required headers, and exact `events` body;
5. package digest and content-addressed package ID.

`overwind_handoff.live_mutation` is always false. The required header names are
instructions for a separately authorized operator; the package contains no
credentials and the application never executes the request. Overwind ingress
deduplicates an exact retry by immutable event ID plus event digest; this batch
endpoint does not declare an HTTP `Idempotency-Key` header.

## Dedicated local outbox

Card-plane state lives only at
`HAPA_LANGUAGE_STATE_ROOT/card-plane/outbox.sqlite3`, separate from learner,
public-Hypercore, recovery, and peer-replica state. The directory and database
are owner-only. SQLite uses foreign keys, a self-contained rollback journal,
and full synchronous durability. Completed reads do not need to create WAL or
shared-memory sidecars.

`card_outbox`, `card_receipts`, `receipt_quarantine`, and idempotency results are
append-only through database triggers. A mutable `source_heads` projection maps
the current committed source digest to its latest immutable event. Changed
source content creates a causally linked `card.revised` event with a monotonic
origin sequence; unchanged content reuses the exact event.

## Delivery truth

The outer application state is authoritative for delivery:

| State | Exact meaning |
| --- | --- |
| `local_unacknowledged` | A current event is absent from the local outbox or lacks an accepted strict receipt. Export/staging does not change this claim. |
| `local_stale` | Committed Card content differs from its latest staged source digest. A new revision must be staged. |
| `acknowledged` | Every current Card revision has an imported exact receipt whose operator-attested fields declare durable Postgres acceptance. Producer authenticity and durability are not independently verified offline. |

Aggregate truth is `local_stale` if any Card is stale, `acknowledged` only when
all current Cards are acknowledged, and otherwise `local_unacknowledged`.
Older superseded events can remain pending without changing the truth of a
newer current revision; counts expose the complete immutable history.

### Required envelope timestamp limitation

Universal envelope v1 requires `timestamps.acknowledged_at` even when an origin
event has not reached a subscriber. Hapa Language fills that inner field with
the committed origin-normalization time solely to satisfy the universal schema.
It is **not** Overwind, Postgres, subscriber, delivery, or publication evidence.
No API, CLI, UI, status projection, or validator uses that field to advance
delivery truth. Only a separate imported receipt stored in `card_receipts` can
advance the outer state to `acknowledged`.

## Exact receipt import

Receipt import is an operator-attested offline trust boundary. The importer
proves exact JSON shape, staged-event binding, outcome consistency, and local
append-only custody. It has no Overwind signing key, trusted live channel, or
Postgres connection, so it cannot prove who produced the bytes or whether the
declared backend actually committed them. A process controlling the same local
account can fabricate an otherwise valid receipt. For Prototype 0.1,
`acknowledged` therefore means **strict imported operator attestation**, not
cryptographically authenticated subscriber custody.

The application imports one response result, not an entire batch wrapper.
Unknown, missing, or outcome-inappropriate fields are rejected and quarantined.
Both accepted outcomes require exact event ID, Card ID, revision, receipt ID,
ledger position, `durable: true`, `authoritative_backend: "postgres"`, and the
outcome-bound HTTP status.

Ledger positions and Overwind watermarks are positive signed 64-bit integers;
larger JSON integers are rejected and quarantined before SQLite insertion.

An `accepted` receipt must have exactly the canonical fields and additionally
bind:

- `origin_ack.node` to `hapa-language-node`;
- `origin_ack.sequence` to the staged event sequence;
- `event_digest` to the staged immutable event digest;
- `overwind_watermark` to the same positive `ledger_position`;
- `http_status` to `201`.

An `idempotent_duplicate` receipt must have exactly the canonical compact field
set emitted by Overwind and `http_status: 200`. Overwind omits origin/digest
fields for that outcome because its durable ledger has already matched the
event identity. The local importer still binds its event, Card, revision,
receipt, and ledger position to one staged event.

`durable: false`, a non-Postgres backend, identity mismatch, digest mismatch,
watermark mismatch, HTTP/outcome mismatch, a receipt for an unstaged event, a
duplicate-field extension, or a ledger/receipt collision cannot acknowledge.
The exact rejected object and a safe reason enter immutable quarantine.

## Surfaces

### API

| Method | Path | Effect |
| --- | --- | --- |
| `GET` | `/v1/card-plane/status` | Read outer local delivery truth and counts. |
| `GET` | `/v1/card-plane/delivery-eligibility` | Read the explicit reviewer gate; loads no token, makes no network call, and opens no outbox. |
| `GET` | `/v1/card-plane/export` | Build and validate the deterministic offline package; no delivery. |
| `POST` | `/v1/card-plane/stage` | Stage current immutable events locally; requires `Idempotency-Key`. Optional `{"dry_run":true}` validates without staging. |
| `POST` | `/v1/card-plane/acknowledge` | Import `{"receipt": {...}}`; requires `Idempotency-Key`. Optional `"dry_run": true` validates against staged history without receipt/quarantine writes. |

All five routes are protected. Browser unsafe methods also require same-origin
CSRF. Contract failures are minimized and expose no external path or receipt
content.

### CLI

```sh
hapa-language card-plane status
hapa-language card-plane delivery-eligibility
hapa-language card-plane export
hapa-language card-plane export --output ./hapa-language-card-plane.json
hapa-language card-plane stage --dry-run
hapa-language card-plane stage --idempotency-key card-plane-stage-001
hapa-language card-plane acknowledge \
  --input receipt-wrapper.json \
  --idempotency-key card-plane-ack-001
hapa-language card-plane acknowledge --input receipt-wrapper.json --dry-run
```

`receipt-wrapper.json` contains exactly `{"receipt": <one ingress result>}`.
For acknowledgement dry-run, the CLI adds the sole optional wrapper field
`"dry_run": true`; validation does not import or quarantine the receipt.
`--output` uses create-only atomic replacement discipline and writes only the
offline package.

### Browser

The Card Plane workspace reads the outer state, shows event/receipt/quarantine
counts, and separately shows the read-only Overwind reviewer gate. The current
gate is blocked with zero eligible events and explicitly reports that network,
token, and outbox effects did not occur. The workspace stages locally and
downloads an offline package. Its controls say
“local” and “never send”; download copy says it is not delivery, sync, or
acknowledgement. It labels imported acknowledgement as operator-attested, not
cryptographically verified. Receipt import remains an API/CLI operator action so the learner
browser does not normalize pasting subscriber authority into an ordinary UI.

## Verification

Focused coverage is in `tests/test_card_plane.py`. It verifies deterministic
bytes, pinned schema hashes, origin custody, validation-only Anvil behavior,
immutable dedicated outbox and revisions, all three truth states, exact accepted
and idempotent receipt bindings, quarantine, API/CLI/UI registration, packaging,
and the absence of network/process imports from both Card-plane modules.

Release evidence is recorded in
`docs/audits/2026-07-15-card-plane-release.md`.

The dedicated spool is included as `card-plane.sqlite3` in verified backup v2.
Restore preserves a newer live immutable superset, installs a newer backup
superset, and rejects conflicting or divergent immutable histories. Legacy
four-member backup v1 bundles are detected but not migrated by this runtime.
