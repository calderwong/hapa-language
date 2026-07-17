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
Exact title, prefix,
directed pair, neighborhood, reciprocal, cycle, coverage, and health queries
are offline, deterministically sorted, digest-bearing, and capped at 100 rows.
Exact and prefix cursors are bound to their query and reject reuse elsewhere.
Compact v2 is not production-active and remains opt-in until its real-scale,
portability, and traversal gates are proved.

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
production routing are untouched. Before compact v2 can be considered for
production activation, it still needs a complete 18,882,228-row build and
measurement, full pagination and full-scan validation, explicit treatment or
pagination of currently bounded/unpaginated graph queries, and portability
evidence across supported SQLite runtimes. Nested compact-v2 sidecar and
external-receipt coverage in a full-data backup/restore rehearsal is also open.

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
python3 -m unittest -v tests.test_corpus_query_core
```
