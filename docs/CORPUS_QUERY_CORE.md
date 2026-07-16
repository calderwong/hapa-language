# WikiDict Corpus Query Core

`hapa_language.corpus_query` builds an immutable, content-addressed SQLite
sidecar from one verified legacy slice receipt. The corpus and its source rows
remain untouched. `CurrentSnapshotIndex` can also open a staged-current graph,
but independently rechecks its database bytes, schema, row counts, directed
pair counts, and semantic content digest before exposing it.

## Production entry points

```python
from hapa_language.corpus import CorpusStore
from hapa_language.corpus_query import LegacyQueryIndexBuilder, CorpusQueryCore

corpus = CorpusStore(state_root)
receipt = LegacyQueryIndexBuilder(state_root, corpus, sealed_slice_receipt).build()
core = CorpusQueryCore(index_directory, current_capacity_receipt=capacity_receipt)
```

The builder publishes `state/wikidict-query-core/indexes/sha256/<prefix>/<digest>`
and `state/receipts/query/<stable-content-digest>.json`. Exact title, prefix,
directed pair, neighborhood, reciprocal, cycle, coverage, and health queries
are offline, deterministically sorted, digest-bearing, and capped at 100 rows.
Exact and prefix cursors are bound to their query and reject reuse elsewhere.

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
