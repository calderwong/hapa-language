# Hapa Language architecture

Status: accepted for Prototype 0.1  
Decision date: 2026-07-14  
Canonical requirements: [PRODUCT_REQUIREMENTS.md](PRODUCT_REQUIREMENTS.md)

## System boundary

Hapa Language is one local-first application with three equal surfaces:

```text
Neoblade web UI ─┐
JSON CLI ────────┼─> application core ─> event ledger ─> SQLite projections
loopback API ────┘          │                    │
                            ├─> corpus store ────────> bulk evidence/projections
                            ├─> artifact store    └─> signed public outbox
                            └─> Node sidecar ───────> Hypercore feeds
```

The application core owns commands, validation, permissions, receipts, truth states, and projection updates. UI, API, and CLI are adapters; none may invent a state transition that the other surfaces cannot express.

## Runtime

- Python 3.9 or newer, using the standard library for the service, SQLite store, CLI, tests, and packaging.
- A static HTML/CSS/JavaScript browser client served by the same loopback origin.
- An app-local Node sidecar on Node 20 or newer for Ed25519 identity operations and Hypercore replication.
- A clean default listener at `127.0.0.1:8893`; `HAPA_LANGUAGE_PORT` may override it and `HAPA_LANGUAGE_HOST` may select only a literal loopback address.
- Mutable state under `~/.hapa-language` by default, overridable with `HAPA_LANGUAGE_STATE_ROOT`, never inside the Git repository.

The app remains useful when Node or Hypercore is unavailable. Local Cards, lessons, practice, review, contribution drafts, backup, and restore continue to work. Publication and peer sync truthfully report `unavailable` or `degraded`; they never report `synced` without an acknowledged receipt.

## Repository map

| Path | Responsibility |
| --- | --- |
| `hapa_language/` | Shared application core, store, service, API, CLI, security, import/export, and sync orchestration |
| `sidecar/` | Pinned Ed25519 and Hypercore JSON process boundary |
| `web/` | Same-origin Neoblade client |
| `schemas/` | JSON Schema and JSON-LD context contracts |
| `data/` | Redistributable candidate Cards and source registry |
| `tests/` | Unit, schema, API, CLI, replay, privacy, and parity proof |
| `docs/` | Product, architecture, operations, content, governance, and audit records |
| `bin/` | macOS managed launcher entry point |

An installed wheel resolves immutable application resources from
`hapa_language/_assets`; a source checkout resolves the same canonical root
directories above. The build includes data, web, schemas, docs, and pinned
sidecar sources/lock, but excludes platform-specific `node_modules`. Managed
launchers keep an authority-free, owner-only runtime receipt outside the code
install and authenticate lifecycle actions against an exact live instance. See
[Packaging and lifecycle](PACKAGING_AND_LIFECYCLE.md).

## Storage and event flow

SQLite runs with foreign keys, WAL journaling, a busy timeout, and explicit migrations. It is authoritative for the private learner ledger and unpublished local drafts/intents. For shared history, an SQLite event is a pending origin outbox record until a matching Hypercore acknowledgement exists; the acknowledged Hypercore origin feed is the source of record, and SQLite's public tables are replayable mirrors/projections. Current Cards, claims, lessons, learner state, contributions, review schedules, credit, and sync state are rebuildable within those custody boundaries.

Every event has a stable identifier, aggregate identity/version, feed sequence, previous digest, canonical payload digest, actor and pseudonym boundary, correlation/causation, privacy/export class, timestamp, schema version, signing key identifier, and signature status. Replaying a valid ordered set is idempotent. A duplicate event identifier with a different digest is quarantined.

Private learner events use a separate non-exportable feed. Raw attempts, transcripts, recordings, hesitations, mastery evidence, and private notes cannot enter a public outbox. A consented contribution is a new minimized public object, not a flag that exposes its private source.

Bulk lexical data occupies a fourth storage boundary at
`STATE_ROOT/corpus/corpus.sqlite3`. Its independent application ID, hashed
migration history, exact-text identities, and rebuildable opportunity
projections keep millions of evidence rows out of signed learner/public
ledgers. Raw snapshot bytes remain in `STATE_ROOT/artifacts`; corpus file rows
bind those artifact digests without duplicating content. See
[Local corpus store](CORPUS_STORE.md).

The canonical corpus can feed two disposable serving tiers without
transferring authority: Elasticsearch 8 for multilingual retrieval and Redis
for bounded hot results. Elasticsearch shadows are content-addressed,
create-only, and exhaustively verified before they can receive a separate
operator review; the implemented runtime has no alias executor or read router.
Redis loss is a cold cache start and always falls back to SQLite. Reviewed Card
events form a different boundary: only explicit reviewed actions and lineage
may later be delivered to Overwind Postgres, never corpus rows or unreviewed
candidates. The current read-only hybrid projection exposes these states across
UI, API, and CLI without opening a service socket. See
[Hybrid storage](HYBRID_STORAGE.md).

Retained peer snapshots occupy a third, isolated boundary below
`STATE_ROOT/peer-snapshots`. `PeerSnapshotStore` owns their immutable canonical
objects and append-only local recovery workflow; `RecoveryCenter` receives
only that store. It has no learner/public `Storage`, recommendation engine,
sync runtime, signer, or publication outbox. Service, API, CLI, and browser
therefore share one deterministic recovery projection without turning cached
peer bytes into local-origin history. Verify, materialize, retry, rebase, and
discard use replica compare-and-swap and stable idempotency; none starts sync,
attempts a network transfer, publishes, or acknowledges. Remote ingestion stays
unavailable until an exact peer signing key can be bound to a trusted verifier.

## Deterministic recommendation projection

Today recommendations are a pure application-core projection over committed
catalog content, the learner's current private profile/history, and an explicit
`as_of` instant. `GET /v1/recommendations/policy`,
`POST /v1/recommendations/preview`, and the equivalent CLI commands call the
same domain function. Previewing never appends an event, updates a projection,
or claims that a lesson works.

The ordering key is lexicographic. Fixed review (`R`), misconception (`M`), and
evidence-gap (`E`) obligations precede the adjustable growth lane. Growth uses
twelve separately disclosed factors, integer basis-point arithmetic, and
round-half-up conversion; unknown evidence remains neutral with full
uncertainty, and interaction cost is explicitly inverted. Candidate codes are
the final stable tie-breaker. All exact supported matches against the learner's
known-language set may become bridge context; no primary or pivot language is
selected.

The committed recommendation catalog is closed over its index, Card, Claim,
facet-source, and profile-document identities. Projection digests bind the
policy, request, learner snapshot, normalized claim set, Card content, and
referenced source content. Any missing, extra, duplicate, unsafe, unsupported,
or identity-drifting row fails closed. The browser allowlists the returned
fields, preserves server order, and sends every slider change back to the
service instead of implementing ranking logic locally.

## Public publication transaction

1. The core validates a deterministic publication intent and its privacy/license policy.
2. SQLite records the intent as `pending`; this is not publication.
3. The sidecar signs and appends the public event to the origin Hypercore feed.
4. The sidecar returns an acknowledgement with feed key, block, length, event identifier, and digest.
5. SQLite records the immutable acknowledgement and updates its projection.
6. A crash after step 3 is recovered by event identifier and feed replay, without a second append.

Public feeds are single-writer/origin-owned. Contributor proposals live in contributor feeds; curator decisions append references to proposals. Conflicting claims coexist. No shared multiwriter core and no last-write-wins cultural truth are introduced in 0.1.

Artifact lineage makes the local boundary visible before the Hypercore step.
Creating a lineage action appends an exact receipt to a private, non-exportable
action record (`local_private`). Publishing materializes only that receipt as a
signed local public event and durable outbox intent
(`local_unacknowledged`). Only the verified Hypercore event ID/digest receipt
may produce `acknowledged`. A deterministic event ID derived from the lineage
receipt closes the crash gap between public/outbox commit and the private
record pointer; reads reconcile the durable outbox and a retry repairs the
pointer without another event.

The Phase A lineage reconstructor can combine explicitly supplied, verified,
trusted peer observations with the same deterministic receipt projection. A
pulled peer event remains replica evidence; it is never appended to the local
origin SQLite public feed and never acquires the local signing identity. The
resident workbench in 0.1 materializes local action receipts only and reports
its reserved `peer_observed` count as zero; automatic replica discovery is not
claimed. Trust attaches only to an exact signing key. Actor labels, feed names,
transport possession, and signatures do not establish cultural authority or
select a claim winner.

The offline recovery workbench is deliberately narrower than the lineage
reconstructor. It reports five independent supplied facts—network, resident,
peer, publication intent, and peer acknowledgement—and never infers one from
another or from `navigator.onLine`. It preserves partial, conflicting,
unverified, quarantined, discarded, and materialized records for inspection,
including exact digests and the current replica CAS version. See
[OFFLINE_RECOVERY.md](OFFLINE_RECOVERY.md).

## Feed topology

- one small catalog core listing current Card-bundle manifests;
- one selectively shareable bundle core per Card/learning bundle;
- optional content-addressed media cores, fetched only with explicit policy;
- block zero is a signed feed declaration binding Hapa node identity, signing key, Hypercore key, schema, privacy class, and origin;
- later blocks are signed Hapa Language event envelopes.

Peers sync the catalog, select by Card/language/community, inspect declarations, and download only selected bundle blocks. Missing media yields an intelligible partial Card with explicit placeholders. Unknown, invalid, blocked, or conflicting peers are quarantined outside trusted projections.

Hyperbee and Autobase are intentionally deferred. SQLite is the local materialized view; 0.1 has no evidenced need for a second embedded projection store or automatic multiwriter linearization.

## HTTP and browser security

- `/health` is the only public capability endpoint.
- `/capabilities` and `/v1/*` require a local bearer token or an authenticated same-origin browser session.
- The first-party loopback page automatically creates or resumes a short-lived HttpOnly, SameSite=Strict session through an empty-body same-origin bootstrap request, then uses a page-memory CSRF token on mutations; no pasteable browser secret exists.
- Mutations reject untrusted `Origin`/`Host`, oversized bodies, unsupported content types, stale versions, and missing idempotency keys where replay matters.
- Responses use a restrictive CSP, `nosniff`, no-store for private data, explicit frame denial, and structured errors without secrets.
- The bearer token, session cookie/signing key, CSRF value, identity key, database, recordings, and backups never enter URLs, public status, logs, Git, or static assets.

## Media and voice

Media artifacts are addressed by SHA-256 and carry source, license, consent, retention, derivation, and availability metadata. Raw and derived artifacts version separately.

The complete lesson path is text and keyboard accessible. Browser speech recognition, speech synthesis, and `MediaRecorder` are capability-detected enhancements. Capture requires an explicit action and visible active state. Recordings are not persisted by default. No browser or operating-system speech feature is described as local unless verified at runtime.

## Governance and truth

Claims carry community, language, region, age group, register, interaction context, medium, time, evidence, confidence, validation facets, and competing/superseded/retracted links. Proposal, review, acceptance-for-teaching, dispute, and retraction are append-only decisions. Origin, verification, and settlement are separate authorities for consequential claims.

Technical integrity proves bytes, ancestry, and custody. It does not prove linguistic truth, community acceptance, or teaching effectiveness.

## Verification gates

- deterministic migrations, replay, backup, and restore;
- tamper, signature, chain, duplicate, and privacy-boundary failures;
- same golden command/receipt/error fixtures through core, API, CLI, and browser;
- two isolated peers with interrupted selective transfer and byte-equivalent projections;
- an offline first-Card loop with missing media and recovery;
- no private learner event in an export, feed, static response, or log;
- Neoblade, keyboard, focus, contrast, responsive, reduced-motion, and forced-color audits;
- clean-install launcher, lifecycle, rollback, and canonical smoke output.

## Decision records

- [ADR 0001 — Runtime, storage, and feature spine](adr/0001-runtime-storage-feature-spine.md)
- [ADR 0002 — Identity, signing, and origin custody](adr/0002-identity-signing-origin-custody.md)
- [ADR 0003 — Hypercore selective replication](adr/0003-hypercore-selective-replication.md)
- [ADR 0004 — Media, voice, and multimodal privacy](adr/0004-media-voice-multimodal-privacy.md)
- [ADR 0005 — Claims, review, and governance](adr/0005-claims-review-governance.md)
- [ADR 0006 — Packaging, port, and recovery](adr/0006-packaging-port-recovery.md)
- [ADR 0008 — Local corpus and expression-opportunity boundary](adr/0008-local-corpus-and-opportunity-boundary.md)
- [Threat and assumption register](THREAT_AND_ASSUMPTION_REGISTER.md)
