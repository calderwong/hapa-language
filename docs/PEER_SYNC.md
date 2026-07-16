# Peer sync and selective Hypercore bundles

Status: implemented prototype boundary

Protocol: `hapa.language.hypercore-sidecar.v1`
Pinned runtime: `hypercore@11.33.2`, `hyperswarm@4.17.0`, Node 20+

## What this implementation proves

Hapa Language uses actual Hypercore feeds, not a JSON export labeled as peer
sync.  The topology is intentionally narrow:

- one origin-owned catalog core;
- one origin-owned core for each selectively shareable Card bundle;
- origin-owned artifact-lineage cores containing minimized receipts only;
- optional media cores (the 0.1 test keeps media absent and reports `partial`);
- block zero is a signed feed declaration binding the Hapa node/key identity,
  Hypercore key, feed type, origin, schema, and public privacy class;
- later blocks are signed Hapa Language event envelopes;
- a peer opens only the selected core keys and asks Hypercore only for block zero
  plus the selected data blocks.

The deterministic release test runs an origin server and a separate peer state
in isolated processes over loopback.  It interrupts a selected bundle after one
data block, proves the other block is absent, resumes it, checks its event digest
and receipt, syncs the catalog, and proves an unselected bundle core was never
created locally.  Hypercore verifies the signed Merkle proof for each sparse
block during transfer.

This is technical custody and reconstruction evidence.  It does not make a
candidate Card true, community-attested, expert-reviewed, or accepted for
teaching.

## Python policy boundary

`hapa_language.sync.build_card_bundle` validates the ordinary Card, meaning
graph, claim, source, and JSON-LD contracts before constructing a signed public
event.  A recursive public-payload scan denies raw attempts, learner IDs,
transcripts, recordings, hesitation/mastery evidence, private notes, private
canaries, and related private fields before the Node process is called.

`catalog_entry_from_bundle` records only selection metadata: Card/version,
language/community selectors, availability/media declarations, bundle feed key,
block position, event ID, and digest.  `build_catalog_metadata` signs a sorted
catalog event.  `select_catalog_entries` produces a deterministic selection.

`build_artifact_lineage_event` validates the exact action and minimized receipt,
binds `actor_ref.key_id` to the signing identity, scans the complete receipt and
event, derives the event ID from the receipt digest, and constructs the
registered `lineage` event. Lineage v1 extensions are always `{}`, and its
optional envelope metadata (`actor_pseudonym`, `correlation_id`,
`causation_id`) is always `null`. Peers use
`reconstruct_artifact_lineage` to verify signatures, feed ancestry and origin
key continuity before the permutation-invariant conflict projection described
in [CONFLICTS_AND_LINEAGE.md](CONFLICTS_AND_LINEAGE.md).

Lineage identity-bearing strings are bounded opaque ASCII tokens; direct prose,
whitespace, controls, and surrogate code points are rejected in Python, Schema,
and Node. Scope lists are different by design: they are bounded human-readable
public publication labels. The recursive scanner rejects registered prohibited
keys and test canaries, but no syntactic scanner can decide whether an otherwise
allowed label or token is semantically private. Origins must use registry-issued
identities and explicitly review every scope label before public-feed append.

`reconstruct_selected_bundles` requires an explicit trust policy:

| Trust state | Projection behavior |
| --- | --- |
| `trusted` | Verify signature, event/payload/content digest, privacy, and JSON-LD before projection |
| `unknown` | Quarantine outside the projection |
| `blocked` | Quarantine outside the projection |

Invalid signatures, altered digests, unsupported bundle contracts, duplicate
event IDs with another digest, and invalid interchange are also quarantined.
Trust entries are pins for the exact signing `key_id`. A peer-controlled
`feed_id` or `actor_id` string cannot inherit a key's trust decision; this
prototype has no alias-binding ceremony, so aliases are denied rather than
guessed. A valid sequence-zero event also pins that signing key as the origin of
its claimed logical feed; a descendant signed by a different key is quarantined
even when both keys are independently trusted and its parent digest is correct.
The privacy scanner covers the complete signed event mapping, not only its
payload. Each bundle must contain exactly one Card, one meaning graph whose
objects exactly match that Card's graph references, and exactly the referenced
claim and source sets. Every claim subject must resolve to that exact graph;
claim-level and validation-facet evidence IDs must resolve to the exact source
closure. Mixed-card closure such as a C01 Card carrying a C02 subject, graph
object, or facet evidence reference is rejected during both origin construction
and peer reconstruction.
Two otherwise valid events cannot win a trusted feed position by input order.
Conflicting event IDs or feed positions quarantine every competing candidate,
and quarantine receipts have a total content-based order, so the complete
reconstruction result and projection digest are invariant under permutation.
An identical invalid event replay is one quarantine fact rather than a
cardinality signal, preserving set idempotence. A minimized observed-input
fingerprint is part of lineage transport quarantine, so distinct invalid byte
variants do not collapse merely because they claim the same identities and
digests; rejected bodies are not retained. Exact byte-like API inputs are
fingerprinted before parsing. A mapping input instead commits to canonical
object identity because any original byte spelling was already discarded by
its upstream parser.
Competing object variants remain visible with their variant digests; there is no
last-write-wins knowledge merge.  Projection lists and their digest are sorted
and byte-deterministic regardless of input ordering.  Missing local media emits
placeholders and `availability.state = partial`; it does not pretend the media
was transferred.

## Node JSON commands

Every non-server command accepts one JSON object on stdin and emits one JSON
object on stdout:

```sh
printf '%s\n' '{"command":"doctor"}' | \
  node sidecar/hypercore.mjs --state-root /tmp/hapa-peer
```

Stdin is decoded once with fatal UTF-8 validation before any command is handled.
An invalid byte therefore rejects the entire input with `invalid_utf8` and
cannot append a declaration or event through replacement-character decoding.

The equivalent argument form is available for lifecycle work:

```sh
node sidecar/hypercore.mjs --state-root /tmp/hapa-origin doctor
node sidecar/hypercore.mjs --state-root /tmp/hapa-origin feed init \
  --feed-id bundle:c01:origin --feed-type bundle
node sidecar/hypercore.mjs --state-root /tmp/hapa-origin serve --port 0
```

Supported commands are:

- `doctor`: reports the exact Node, Hypercore, and Hyperswarm versions and the
  explicit absence of Hyperbee/Autobase.
- `feed.init`: idempotently creates a `catalog`, `bundle`, `media`, or `lineage` core and
  appends its signed declaration at block zero.
- `feed.append`: rejects duplicate JSON members recursively before parsing,
  privacy-scans and verifies the exact canonical signed event bytes, enforces
  aggregate consent/cohort safety and the declared feed contract, rejects an
  event-ID/digest conflict, appends once, and returns an acknowledgement.
- `feed.inspect`: reports feed length and the exact locally present/missing data
  blocks.  It never reports sparse proof nodes as application data.
- `feed.verify`: verifies every present application block and reports missing
  sparse blocks as `partial`.
- `serve`: opens registered origin cores on a literal loopback address and
  multiplexes actual Hypercore replication over its Noise protocol stream.
- `sync-select`: opens only requested feed keys, updates their authenticated
  remote lengths, fetches block zero and requested block indexes, validates
  expected event IDs/digests, and persists sparse replicas.

`sync-select` accepts `max_blocks` to model an interrupted transfer.  Declaration
block zero is always fetched and does not consume that data-block budget.  A
second call reuses already present blocks and reports `resumed: true`.  A wrong
expected digest clears the rejected local data block and returns
`digest_mismatch`; a later correct request can repair it.

A sparse descendant is not an acknowledged Hapa event merely because Hypercore
verified its Merkle proof. If block 2 arrives while application block 1 is
absent, block 2 is retained as `unverified`, the result is `partial`, its missing
ancestry is reported, and no receipt is emitted for it. Once every predecessor
is present, the sidecar verifies the complete event/signature/digest chain before
issuing any descendant receipt. `feed.verify` applies the same rule.

Append validates the exact complete Hapa event-envelope field set and scans the
entire envelope recursively, including top-level fields and extensions. Unknown
top-level fields and private learner keys are denied even if an origin key signed
the bytes. Duplicate members (including nested or escaped-name duplicates) are
rejected before JSON member collapse, so a second `payload` cannot replace or
hide the bytes which were authenticated.

The same lossless pre-parse pass renders the complete envelope with the shared
Python canonical-JSON rules: Unicode-code-point key order, compact separators,
normalized JSON strings, Python-compatible integer/float spellings, and no
surrounding whitespace. `event_canonical` must be byte-for-byte equal to that
rendering. JSON keys and values must contain Unicode scalar values: unpaired
high or low surrogates are rejected, while valid supplementary characters are
preserved. Reordered top-level members or added whitespace are rejected before
append even if the origin key signed a digest over those alternate bytes; no
block or acknowledgement receipt is created. This also makes the Node event and
payload digest inputs identical to `hapa_language.events.event_digest` and
`payload_digest`. Inspection embeds the authenticated canonical block bytes
without converting integers through JavaScript `Number`, so integers beyond
`Number.MAX_SAFE_INTEGER` remain exact. JSON-lines output escapes NEL and Unicode
line/paragraph separators to keep each response on one physical line without
changing the decoded string value.

The declaration's `feed_type` binds every later event to one exact contract:

| Feed type | Event type | Aggregate | Payload kind | Payload schema |
| --- | --- | --- | --- | --- |
| `catalog` | `peer.catalog.published` | `peer_catalog` | `catalog` | `hapa.language.peer-catalog.v1` |
| `bundle` | `peer.card_bundle.published` | `card_bundle` | `card_bundle` | `hapa.language.peer-card-bundle.v1` |
| `media` | `peer.media.published` | `media` | `media` | `hapa.language.peer-media.v1` |
| `lineage` | `peer.artifact_lineage.published` | `artifact_lineage` | `artifact_lineage` | `hapa.language.artifact-lineage.v1` |

For `aggregate_research` / `consented_aggregate`, the sidecar mirrors the
storage partition boundary: `payload.consent.allowed` and
`payload.consent.cohort_safe` must both be exactly `true`. Calling
`feed.append` directly cannot bypass either policy.

The append acknowledgement has exactly the storage contract fields:

```json
{
  "feed_key": "64 lowercase hex characters",
  "block_index": 1,
  "feed_length": 2,
  "event_id": "urn:hapa:language:event:...",
  "digest": "64 lowercase hex characters"
}
```

SQLite may record this immutable receipt through
`Storage.acknowledge_publication`.  A local outbox intent without this matching
receipt remains `local-unacknowledged`. `feed_length` is the historical feed
length immediately after that event's first append (`block_index + 1`), not a
live feed-size observation. An idempotent retry after later events returns the
same original receipt byte-for-byte; `feed.inspect.feed_length` reports the
current length. This stability prevents a legitimate retry from conflicting
with an acknowledgement already stored by SQLite.

## Truthful states

`hapa_language.sync.sync_status` never infers publication from an intent or from
dependency installation alone:

| Adapter/evidence | Status | Shared-history state |
| --- | --- | --- |
| script, Node, or dependency unavailable | `unavailable` | `local-unacknowledged` |
| adapter runs but doctor gate is not healthy | `degraded` | `local-unacknowledged` |
| valid local publication intent, no receipt | `pending` | `local-unacknowledged` |
| matching immutable feed/block/event/digest receipt | `acknowledged` | `acknowledged` |
| selected bytes usable but media/blocks absent | `partial` | never promoted to complete |
| peer/key/event verification denied | `quarantined` | excluded from trusted projection |

## Application service, API, and JSON CLI

`PeerSyncRuntime` is injected into `HapaLanguageService` and is the only
application-core caller of this sidecar. Protected API and JSON CLI adapters
expose the same `status`, `doctor`, `init`, `catalog`, `select`, `append`,
`verify`, `inspect`, `push`, and `pull` results and sanitized errors. Mutating
actions use a persisted idempotency-key/request-digest record; a same-command
retry preserves the feed key/receipt and another command with that key is
rejected.

`append` proves a real origin feed receipt but does not change SQLite
publication custody. `push` loads only a stored signed public event with an
existing pending intent, re-verifies the appended block, and then asks SQLite
to accept the exact receipt. `select` and `pull` return transfer evidence with
`acknowledged: false` and never call the origin acknowledgement method. The
network boundary is literal loopback in 0.1.

The source checkout and clean wheel are both tested packaging boundaries. The
wheel includes the sidecar sources, manifest, and exact lockfile under its
closed asset tree, but not platform-specific `node_modules`; a wheel-only
installation therefore reports the optional adapter unavailable until the
pinned dependencies are installed beside those sources. API and CLI support
are implemented independently of browser UI; no browser peer-sync controls are
claimed.

## Runtime custody and recovery

All mutable feed material lives below the selected state root:

```text
STATE_ROOT/
  identity/                 # owner-only Ed25519 keys shared with identity.mjs
  hypercore/
    registry.json           # public feed keys and relative storage paths only
    origin/<feed hash>/      # writable origin Hypercores
    replicas/<feed key>/     # sparse read-only peer replicas
```

The registry never contains a secret key.  Origin Hypercore signing material is
kept in Hypercore's owner-only storage; Hapa Ed25519 private material never
crosses stdout.  Appending is idempotent by event ID/digest, so a crash after a
Hypercore append can recover the existing receipt without appending the event a
second time.

Before every read, creation, or open, the sidecar checks lexical and resolved
containment below the real state root and rejects symlinks in the identity,
registry, origin-feed, replica-feed, and existing Hypercore storage trees. A
symlinked feed directory therefore cannot redirect a write outside the chosen
state root.

## Verification

Install the app-local, locked dependencies and run the focused gates:

```sh
(cd sidecar && npm ci)
python3 -m unittest tests.test_sync tests.test_hypercore tests.test_conflict_sync tests.test_conflict_hypercore -v
```

The prototype intentionally does not use Hyperbee or Autobase.  Hyperswarm is
pinned and doctor-checked for the planned discovery path; the deterministic 0.1
serve/sync proof uses direct loopback rather than claiming a tested public DHT,
internet-scale discovery, moderation, NAT traversal, or replicated-byte erasure.
