# WikiDict Corpus Query Core

`hapa_language.corpus_query` builds an immutable, content-addressed SQLite
sidecar from one verified legacy slice receipt. The corpus and its source rows
remain untouched. `CurrentSnapshotIndex` can also open a staged-current graph,
but independently rechecks its database bytes, schema, row counts, directed
pair counts, and semantic content digest before exposing it.

## Builder entry points

```python
from hapa_language.corpus import CorpusStore
from hapa_language.corpus_query import (
    CorpusQueryCore,
    LegacyQueryIndexBuilder,
    QUERY_STORAGE_PROFILE_V2,
    legacy_query_index_directory,
)

corpus = CorpusStore(state_root)
receipt = LegacyQueryIndexBuilder(
    state_root,
    corpus,
    sealed_slice_receipt,
    storage_profile=QUERY_STORAGE_PROFILE_V2,
).build()
directory = legacy_query_index_directory(state_root, receipt)
core = CorpusQueryCore(directory, current_capacity_receipt=capacity_receipt)
```

The public schema, receipt, user-version aliases, and builder default remain
legacy v1. The example opts into compact v2 explicitly; that invocation publishes
`state/wikidict-query-core/indexes/v2/profiles/sha256/<profile-prefix>/<profile-digest>/snapshots/sha256/<content-prefix>/<content-digest>`
and a receipt below
`state/receipts/query/v2/profiles/sha256/<profile-prefix>/<profile-digest>/`.
Full scan, exact title, prefix, directed pair, neighborhood, reciprocal, and
cycle queries are offline, deterministically sorted, digest-bearing, and
capped at 100 rows per response. Coverage and health are bounded summaries.
Every paginated cursor binds the snapshot and complete query semantics, rejects
cross-provider or cross-query reuse, and has a closed method-specific shape.
`scan` is the bounded rebuild/audit primitive: consumers must follow its opaque
cursor until `next_cursor` is null rather than request an unbounded export.
Compact v2 is not production-active and remains opt-in until its real-scale
and portability gates are proved.

## Compact v2 storage profile

Version 2 removes only values that the sealed legacy contract proves are
invariant for every query row: `namespace_status`, the row-kind-to-semantic-
status mapping, evidence-source kind, discovery eligibility, and the legacy
uncertainty label. Their closed policy is stored once in database metadata and
in the sealed receipt. The builder rejects a source row whose namespace or
semantic status disagrees with that policy. The reader verifies the exact
policy, storage-profile digest, database digest, schema fingerprint, closed
metadata map, reconstructed content digest, and row count before returning a
result.

The public row shape does not change. Readers reconstruct the exact v1 status,
evidence-source, eligibility, and uncertainty strings. Stable row IDs,
`stable_content_sha256`, `index_content_sha256`, identity-row digests, query
results, ordering, and result digests are identical between v1 and v2. A v2
receipt omits a wall-clock build field and mutable whole-corpus digest. Its
closed fields bind a literal-pinned canonical DDL fingerprint and the SQLite
library version, source ID, and sorted compile options. The runtime-bound
storage-profile digest is part of both v2 addresses, so indexes built under
different SQLite runtime profiles can coexist instead of colliding at one
source-only path. Fixture rebuild bytes and
receipts are deterministic only for identical sealed fixture/input bytes under
the same query-core implementation and the same bound SQLite runtime. Runtime
portability is not yet established.

Existing v1 indexes remain readable at
`state/wikidict-query-core/indexes/sha256/<prefix>/<digest>`. A caller may
use the default or select `QUERY_STORAGE_PROFILE_V1` explicitly; v1 and v2 use
separate index and receipt paths and may coexist. Compatibility evidence covers
the frozen v1 schema and receipt contract through an independently written
pre-v2 fixture. It is not a claim that every historical SQLite runtime or
unrecorded v1 variant is portable.

Each published index directory has an exact two-member layout:
`index.sqlite3` and `receipt.json`. Publication fsyncs both receipt writes and
the database member, fsyncs the complete staging directory before its atomic
rename, and fsyncs the final directory's parent after the rename. The external
receipt is staged under a deterministic receipt-bound name, fsynced, published
without overwriting an existing name, and fsynced with its immediate parent.
A retry repairs a missing or partial derivative receipt from the verified final
index, closes an interrupted hard-link publication, and re-fsyncs an existing
matching receipt and parent. A different valid receipt or unsafe member fails
as a conflict. Existing final indexes are reused only when their profile,
schema, stable digest, slice receipt, custody receipt, and derived address all
bind the current request. These are immediate-member and immediate-parent
durability guarantees, not a claim that every ancestor directory has been
fsynced.

At the sealed historical count of 18,882,228 rows, lifting these repeated
strings avoids an analytically bounded 2.60--2.66 GiB of raw row payload before
SQLite record/page overhead. That is not a measured real-file reduction: the
18.9-million-row sidecar was not rebuilt for this change. Focused fixtures use
`dbstat` to prove lower `entries` payload and exact v1/v2 query parity. The
canonical corpus, retained compaction sessions, current-snapshot state, and
production routing are untouched. The production-parity runner now performs
full bounded scan traversal, paginates every graph-query fixture, builds v1 and
v2 sequentially, and compares restored-provider digests. Full-data v3 now
selects the exact two members of every state-relative registered v1 or v2
legacy provider and repeats an offline query oracle during verify and restore.
Those mechanisms are fixture-proven only. Before compact v2 can be considered
for production activation, it still needs the complete 18,882,228-row run and
physical measurement, review of that production receipt, and portability
evidence across supported SQLite runtimes.

## Immutable production-parity rehearsal

`ReadOnlyCorpusStore` opens an explicitly selected quiescent corpus image
without invoking the owning writer initialization path. It requires an
owner-held single-link database with no WAL/SHM/journal sidecars, uses SQLite
immutable read-only mode, and verifies that the file identity did not change.
`LegacyQueryIndexBuilder` accepts that reader only when its output state root
is separate from the source.

`hapa_language.corpus_query_parity.run_query_production_parity` regenerates the
full seal, capacity-gates sequential v1/v2 builds, traverses all bounded pages,
checks query plans and semantic digests, restores each provider by exact byte
copy, and removes its temporary trees. It never activates a provider. See the
[production-parity operator contract](CORPUS_QUERY_PRODUCTION_PARITY.md).

Every row exposes its snapshot, direction, original UTF-8 bytes, source
custody, eligibility, and uncertainty. Legacy numeric namespace remains
unknown and discovery eligibility remains false. Topic alignment is never
reported as lexical equivalence or teaching acceptance.

If a staged-current provider is absent, `CorpusQueryCore.status()` returns
`missing_current_snapshot`; when a verified, unexpired failed capacity receipt
is supplied it returns `capacity_blocked`. An expired or legacy capacity
observation remains embedded as audit evidence but returns
`current_capacity_observation_expired` rather than acting as a permanent
blocker. Neither state is promoted or described as current production coverage.
`persist_current_snapshot_debt(state_root, receipt)` writes that typed state
under `state/receipts/current/` for backup custody without rewriting older
receipts.

Run focused verification with:

```text
python3 -W error::ResourceWarning -m unittest -v \
  tests.test_corpus_query_core tests.test_corpus_query_parity
```
