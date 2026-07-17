# Hybrid corpus, search, cache, and reviewed-Card storage

Status: projection contracts, a literal-loopback Elasticsearch 8 shadow
runtime, append-only hybrid status, a preflight-gated literal-loopback Redis
RESP runtime, safe corpus-compaction staging, and reviewed-Card eligibility are
implemented; production projection serving and reviewed Card delivery are not
wired
Reviewed: 2026-07-16

The approved storage shape preserves one authority for each kind of truth. Exact
source artifacts and Hapa Language SQLite hold the local corpus. Elasticsearch
and Redis are disposable serving projections. Overwind Postgres is the intended
durable subscriber for explicitly reviewed Card actions and their lineage; it
is not a corpus store and it does not turn a candidate into accepted teaching
content.

```text
immutable source artifacts
          |
          v
Hapa Language SQLite (canonical local corpus)
          |
          +-- content-addressed bounded query rows -------> local query SQLite
          |                                                 (rebuildable)
          |
          +-- eligible, snapshot-bound search documents --> Elasticsearch
          |                                                 (rebuildable)
          |
          +-- bounded, expiring query results -------------> Redis
          |                                                 (rebuildable)
          |
          +-- explicitly reviewed Card events ------------> Overwind Postgres
                                                            (durable receipts,
                                                             actions, lineage)
```

No arrow changes the truth class of its input. Projection, caching, delivery,
and receipt storage are distinct operations.

## Authority and custody

### Immutable source artifacts

The artifact vault retains exact acquired bytes and acquisition metadata. A
verified artifact can be imported again and compared by digest; it is not
silently replaced by an Elasticsearch document, Redis value, or Overwind Card.
Artifact custody, backup, and current-snapshot activation remain governed by
[WikiDict acquisition and offline custody](WIKIDICT_ACQUISITION.md),
[full-data backup v3](FULL_DATA_BACKUP_V3.md), and the exact import receipts.

### Hapa Language SQLite

SQLite is the canonical local corpus and recovery basis for normalized titles,
aliases, source rows, snapshot identity, import state, namespace evidence, and
quality gates. A query result from another tier is valid only while it remains
bound to the same canonical snapshot and returns the same ordered identities.
If stores disagree, SQLite wins and the projection is taken out of service.

SQLite size is not a reason to transfer authority to a serving tier. Measured
page accounting and safe compaction are specified in
[canonical corpus storage optimization](CORPUS_STORAGE_OPTIMIZATION.md).

The local legacy query SQLite sidecar is also rebuildable rather than
authoritative. Public aliases and the builder default remain v1; compact v2 is
an explicit opt-in profile in a separate path. It stores the closed legacy
namespace, semantic-status, eligibility, evidence-source, and uncertainty
policy once instead of repeating invariant strings in every query row. It
reconstructs the exact v1 public values and verifies the same stable row IDs
and content digest. Its receipt binds the frozen canonical DDL fingerprint and
the SQLite library version, source ID, and sorted compile options. Deterministic
fixture bytes and receipts are claimed only for identical sealed fixture/input
bytes under the same query-core implementation and bound SQLite runtime.
The DDL fingerprint is literal-pinned, and the runtime-profile digest is part
of both v2 index and external-receipt addresses so runtime-specific rebuilds do
not collide at a source-only path.

Each sidecar directory is closed to `index.sqlite3` and `receipt.json`.
Publication fsyncs the members and completed stage before atomic rename, then
fsyncs the final directory's immediate parent. The external receipt uses a
deterministic fsynced temporary and exclusive hard-link publication; retry
recovers missing, partial, or interrupted derivative publication from the
verified final index and re-fsyncs matching state, while a different valid
receipt fails as a conflict. Existing finals must bind the requested profile,
schema, source, slice, custody, and address. This does not claim ancestor-
directory fsync coverage. Frozen-v1 compatibility is proved through
an independently written pre-v2 fixture, not across every historic runtime or
unrecorded variant. Fixture parity and `dbstat` reduction are verified. The
immutable parity runner now rebuilds v1/v2 sequentially, follows every bounded
query cursor, compares exact restored-provider digests, and removes the
temporary sidecars; full-data v3 also closes registered v1/v2 provider bytes
and restore oracles. Those paths remain fixture evidence. The 18.9-million-row
sidecar has not been rebuilt, measured, backed up under the new provider
closure, or activated, and this profile does not shrink or replace the
canonical corpus.

### Elasticsearch

Elasticsearch is eligible only for multilingual search, autocomplete, fuzzy
retrieval, and facets that can be reconstructed from canonical local data. The
implemented projection core:

- pages namespace-zero titles in stable ID order;
- binds every document and batch to the source snapshot ID and SHA-256;
- carries normalized aliases with closed kinds and deterministic ordering;
- labels every document `rebuildable_search_only`;
- explicitly sets lexical-equivalence and teaching-acceptance claims to false;
- emits deterministic, bounded Elasticsearch bulk NDJSON.

An indexed hit is discovery assistance, not a lexical sense match, expression
gap, reviewed claim, or accepted Card. Elasticsearch never writes back into the
canonical corpus. The implemented Elasticsearch 8 contract uses only built-in
analysis components for English, Italian, Japanese, Chinese, Vietnamese, and
Korean. It preserves raw UTF-8 and caller-verified NFC forms as separate
keywords, retains diacritics, confines CJK width normalization to a search
derivative, and accepts only explicit direct no-pivot transliterations under
closed rights and namespace eligibility.

Deterministic rebuild plans bind the physical index, exact content manifest,
bulk receipts, source snapshot, and a reviewed-but-unexecuted atomic alias
plan. Typed observations distinguish unavailable, incompatible, stale, partial,
and ready-but-unactivated projections. The credential-free literal-loopback
runtime can create one exact physical shadow, submit every closed
`create`-only batch, refresh it, observe the Elasticsearch major and exact
mapping, read the current alias target, and exhaustively scan the physical
index in `document_id` order. It recomputes the global content manifest, source
snapshot, six-language counts, and document count before appending a verified
runtime receipt. Its HTTP transport disables proxies and redirects, rejects
credentials and authority-bearing headers, fixes one literal loopback origin,
bounds bodies and timeouts, and performs no automatic retry.

The runtime has no alias mutation, delete, generic indexing, read-routing,
Redis, Card, or Overwind method. A separate alias-review record can bind a
ready receipt, full-corpus closure, backup receipt, benchmark receipt,
reviewer, and exact cutover digest, but that record explicitly cannot execute
the cutover. The service, API, CLI, and browser project the append-only receipt
inventory without opening a socket or creating state. A production SQLite-to-
document streaming runner, scheduler, live real-corpus receipt, separate CAS
alias executor, read router, and post-cutover monitoring remain unwired.

Every bulk capability is reparsed as canonical UTF-8 NDJSON immediately before
transport. Only exact `create` pairs targeting the bound physical shadow index
are accepted; delete, update, generic index, serving-alias, routing, reordered,
duplicate, noncanonical, or document-drift payloads fail before the injected
transport runs. A bounded batch alone remains partial. `ready_unactivated`
requires a terminal SQLite inventory, positive inventory counts for all six
languages, every validated batch, and exact global document/source/rights and
plan bindings; the 500-document request ceiling is separate from total corpus
completeness.

### Redis

Redis may hold popular prefixes, bounded neighborhoods, and top opportunity
queues only as expiring acceleration records. The implemented hot-result core
accepts only a validated bounded local query result that is offline, digest
bound, and explicitly not lexical equivalence or teaching acceptance. Each
record is keyed by a digest of snapshot identity plus query, is limited to 100
items and one MiB, and expires in at most one hour.

The injected adapter adds a closed policy for a dedicated loopback instance:
512 MiB maximum memory, 4,096 application-managed keys, 64 KiB values,
one-hour maximum TTL, bounded invalidation and eviction streams, and bounded
single-attempt stampede locks. Values contain opaque Hapa identities, digests,
timestamps, and policy metadata only. Every apparent hit is hydrated and
verified through an injected authoritative SQLite loader before it may be
returned. Snapshot, ranking, eligibility, and Card-retraction generation
changes invalidate affected records.

The production socket boundary is now implemented without a Redis client
dependency. `DedicatedRedisRuntime` accepts only a literal `127.0.0.1` or
`::1` RESP endpoint and cannot discover, install, launch, or reconfigure a
server. Its read-only, short-lived preflight observes `INFO server` and exact
`CONFIG GET` values. Eligibility requires Redis major 8 (and an exact full
version when the operator pins one), standalone mode, only loopback bind
addresses including the selected endpoint, protected mode, exactly 512 MiB
`maxmemory`, `noeviction`, one database, and both AOF and snapshot schedules
disabled. Any mismatch prevents adapter construction.

The preflight receipt is closed and digest-bound. It contains the observed
version and safe configuration facts plus a SHA-256 epoch derived from the
server run ID; it never contains the run ID or credential. It expires after 60
seconds by default and is never refreshed implicitly. This proves only the
bounded configuration observed at that moment. It is not a persistence,
durability, backup, availability, or authority receipt.

After a passing preflight, every adapter action becomes one bounded RESP
`EVAL`. The static operation keeps values and internal registries under
`hapa-language:v1`, applies server TTLs, deterministic application-owned
eviction, bounded tombstones and invalidation/eviction streams, and one-shot
stampede locks. Socket loss becomes typed unavailable fallback, corrupt or
generation-mismatched values become stale fallback, tombstones report
eviction, a changed run ID reports restart, and Redis OOM becomes
`unavailable` with reason `redis_oom`. None of those states can bypass the
independent SQLite hydration performed for every resolution.

Redis identities never select or constrain the authoritative rows. The safe
adapter invokes a zero-argument SQLite loader, independently derives its
ordered identities, and accepts cache parity only when both identity order and
result digest match. Forged, corrupt, or reordered hints become stale fallback
metadata. Consequently this adapter proves a safe boundary, not yet an end-to-
end speedup; a performance-ready router needs a separately trusted lookup
strategy that preserves the same independence.

A cache miss, expiry, eviction, restart, or complete Redis loss is normal. The
caller must return to the canonical query path and may repopulate the cache from
the resulting validated value. Redis is never restored as authority and never
acknowledges a Card. No dedicated instance has been configured or contacted by
this implementation slice. Runtime configuration custody, a production
cache-fill path, read router, service/API/CLI/browser health surface, restart
and pressure evidence, and a real workload receipt are not currently wired.

### Overwind Postgres

Overwind is the reviewed-event boundary. Only an explicit reviewer-approved
Card proposal, supersession, retraction, relationship, or governance action is
eligible to cross it. The source review decision and event identity must be
preserved; delivery cannot manufacture review, cultural authority, lexical
truth, or pedagogical acceptance.

The one-shot client core is implemented separately from the existing offline
Card Plane. It restricts delivery to an explicit loopback Overwind origin,
keeps the bearer token in the authorization header, validates the immutable
events and strict Postgres-bound receipts, never automatically retries an
ambiguous outcome, and does not mutate the local outbox or import receipts.
HTTP 207 and malformed success responses fail closed. A validated response
still requires the existing explicit local receipt-import step before local
delivery truth changes.

The read-only service, API, CLI, and browser eligibility surface is wired. It
examines current Card provenance before any credential or outbox access and
reports all ten candidates blocked with zero eligible events. There is still no
reviewed-event selector, runtime configuration loader, live delivery action, or
scheduled delivery worker wired to the client. The existing Card Plane therefore
remains an offline export/stage/receipt-import workflow as documented in
[the Universal Hapa Card-plane boundary](CARD_PLANE.md).

Most importantly, the ten currently shipped prototype Cards are
`candidate_not_accepted_for_teaching`. Their availability records all say
`review_required: true`, and the validation facets and missing native/community
review are evidence gaps, not approvals. They are **not reviewer-approved
events and are not eligible for live Overwind delivery**. No automatic ranking,
Anvil validation, local staging, or successful network call may override that
gate.

## Implemented state versus operating state

| Layer | Implemented now | Not yet wired or evidenced |
| --- | --- | --- |
| Artifact custody | Immutable local artifacts, digests, import receipts, backup/restore contracts | Completion and activation of the exact current WikiDict corpus |
| SQLite corpus | Canonical schema, bounded query core with snapshot-bound pagination for full scan/exact/prefix/pair/neighborhood/reciprocal/cycle, default v1 and runtime-profile-addressed opt-in compact-v2 sidecars, immutable sequential parity runner, fixture-proven v1/v2 full-data provider closure and restore oracle, snapshot/QA/recovery contracts, storage audit, fail-closed offline compaction staging, a verified unactivated real-corpus v5 candidate, and a verified retained same-device clone restore | 18.9-million-row v1/v2 build/measurement/parity receipt, SQLite-runtime portability, a new real provider-inclusive full-data backup/restore, any compact-v2 production activation, independent-device/full-application backup evidence, operator activation and post-swap review of the sealed candidate, plus a current-snapshot production cutover |
| Elasticsearch | Six-language Elasticsearch 8 contract, deterministic snapshot-bound documents/bulk/rebuild receipts, literal-loopback shadow create/bulk/refresh, exhaustive mapping/alias/document observation, append-only runtime receipts, non-executing promotion review, and read-only UI/API/CLI status | Production SQLite-to-document streaming runner, background scheduling, reviewed CAS alias execution, read routing, post-cutover monitoring, and real-corpus benchmark/receipt |
| Redis | Digest-bound records, authoritative SQLite hydration, a dependency-free literal-loopback RESP transport, exact dedicated-instance preflight, atomic TTL/eviction/invalidation/lock operation, and typed unavailable/stale/evicted/restart/OOM fallback | Dedicated-instance configuration custody, live observation receipt, production cache fill/read routing, service/API/CLI/browser monitoring, restart/pressure evidence, and real workload evidence |
| Overwind | Explicit one-shot loopback client, exact receipt validation core, and read-only UI/API/CLI reviewer gate | Reviewer-approved event source, configuration custody, live delivery action, reconciliation control, live evidence, and authenticated receipt provenance |
| Shadow benchmark | Deterministic receipt builder with exact ordered-result parity and p50/p95 metrics | A live runner, production-scale receipt, operator review, and any routing activation |

“Implemented” in this table means local contract code and focused tests exist.
It does not mean an Elasticsearch or Redis service is installed, that a live
Overwind request has occurred, or that hybrid serving is enabled.

## Failure and rebuild rules

1. **Keep authority resident.** Immutable artifacts and the canonical SQLite
   corpus remain available throughout projection work. Elasticsearch and Redis
   are never the only copy of any source or normalized corpus fact.
2. **Build from one sealed identity.** A projection build names one snapshot ID
   and SHA-256. Mixed-snapshot batches, mismatched documents, duplicate IDs, or
   weakened truth labels fail before emission.
3. **Shadow before routing.** Populate a new projection without changing the
   serving path, compare exact ordered result identities, record performance,
   and require an explicit operational review. A benchmark recommendation does
   not activate routing.
4. **Discard on disagreement.** Any parity, digest, snapshot, normalization, or
   bound failure removes the affected projection from eligibility. Reads fall
   back to SQLite; operators rebuild from canonical truth rather than patching
   projected records into authority.
5. **Treat cache loss as a cold start.** Redis loss requires no authority
   recovery. Expired or absent records are recomputed from the active canonical
   snapshot under the same bounds. A failed or expired dedicated-instance
   preflight leaves Redis out of the serving path; it never triggers a
   configuration mutation or automatic retry.
6. **Rebuild search, do not restore authority from it.** Elasticsearch loss or
   corruption triggers a full or checkpointed rebuild from SQLite. Search hits
   are never imported back as corpus rows.
7. **Stop on canonical damage.** If artifact or SQLite integrity fails,
   projection serving stops. Recovery uses verified artifacts and full-data
   backup/restore; Elasticsearch and Redis cannot repair canonical custody.
8. **Fail closed at Overwind.** A definitive rejection leaves the local event
   unacknowledged. A transport failure, partial response, or malformed success
   may be ambiguous and is never retried automatically. Reconciliation uses
   immutable event IDs and exact receipts before an operator chooses another
   action.
9. **Never infer review from durability.** Even an exact durable Postgres
   receipt proves a declared storage outcome for one event. It does not prove
   that its content was linguistically, culturally, or pedagogically accepted.

## Shadow benchmark receipt

`build_shadow_benchmark_receipt` creates
`hapa.language.hybrid-shadow-benchmark.v1`. A receipt covers between 1 and
10,000 uniquely identified samples. For each query it accepts:

- a bounded query-kind label;
- positive SQLite and Elasticsearch elapsed nanoseconds;
- optional positive Redis elapsed nanoseconds;
- the exact ordered identity lists returned by SQLite, Elasticsearch, and,
  when exercised, Redis.

The emitted receipt stores digests of those identity lists, per-sample parity,
aggregate parity failures, and p50/p95 latency metrics. Ordering is part of
parity: an identical set in a different order fails. It recommends
`hybrid_projection_eligible_after_operational_review` only when every sampled
search/cache result has exact parity and Elasticsearch p95 is lower than SQLite
p95. Otherwise it recommends `retain_sqlite_serving_path`.

Every receipt states that SQLite remains canonical, search and cache are
rebuildable, and the benchmark does not activate routing. The receipt builder
and focused fixture tests exist; no production-scale hybrid benchmark receipt
or live routing decision has yet been recorded.

## Activation gate

Hybrid serving is eligible for a later release only after all of the following
are true:

1. the exact active SQLite snapshot and artifact backup verify;
2. live Elasticsearch and a separately dedicated Redis instance enforce the
   implemented closed contracts and expose safe health/fallback behavior;
3. a representative, production-scale shadow receipt has zero parity failures
   and passes a documented latency/resource budget;
4. restart, eviction, corruption, rebuild, rollback, and mixed-snapshot tests
   pass without losing canonical availability;
5. an operator explicitly approves the routing change;
6. Overwind delivery remains separately gated by an explicit reviewer decision
   for each eligible Card event and by strict receipt handling.

Until then, SQLite remains both canonical and the active serving fallback, and
the current Cards remain local candidates requiring review.
