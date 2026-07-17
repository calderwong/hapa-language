# Corpus query production-parity runner

Status: implementation and bounded fixture evidence complete; real 18,882,228-row run not yet executed

Reviewed: 2026-07-16

`hapa_language.corpus_query_parity` is the fail-closed rehearsal for rebuilding
the legacy v1 and compact v2 query sidecars from an explicitly selected sealed
corpus image. It does not activate either provider, change the selected corpus,
or promote title alignments into lexical evidence.

## What the runner proves

One successful receipt proves all of the following for the selected cut:

- the source database was owner-held, single-link, free of WAL/SHM/journal
  sidecars, and opened with SQLite `mode=ro&immutable=1`;
- the complete six-language slice seal was regenerated and matched either the
  exact full seal receipt or the reviewed real-seal summary and source identity;
- baseline v1 and compact v2 were built sequentially through the existing
  `LegacyQueryIndexBuilder`, never concurrently;
- a fresh capacity observation authorized each build and restore-copy phase;
- every provider row was traversed through bounded `CorpusQueryCore.scan`
  pages, and every exact, prefix, directed-pair, neighborhood, reciprocal, and
  cycle fixture query was followed until its opaque cursor ended;
- all query-plan and health checks passed;
- an exact byte copy of each two-member provider reopened and reproduced the
  same semantic provider-report digest; and
- each phase tree and the final run workspace were inventoried and removed
  exactly before the parity receipt was published.

The provider report digest excludes wall-clock and resource observations. It
therefore compares v1, compact v2, and their restored copies on ordered query
semantics rather than timing or physical database size. Resource receipts
retain elapsed time, process CPU, maximum resident memory, and traversed rows
as measured observations.

## Source and output boundary

The source state directory, exact corpus database, output directory, source
catalog, acquisition receipt, and seal authority are all explicit operator
selections. The source and output trees must be disjoint. The owning
`CorpusStore` initializer is deliberately not used because it may migrate,
repair modes, create directories, or initialize WAL. `ReadOnlyCorpusStore`
instead validates the existing schema and database identity without an owning
open. It rechecks device, inode, byte length, mode, modification/change times,
and sidecar absence before and after every connection and major phase.

The source image must be quiescent. The runner does not checkpoint a live WAL,
copy an active database, infer which retained image the operator meant, or
search arbitrary local state. If safe immutable reconstruction is unavailable,
it stops before building.

## Capacity protocol

The two build peaks are explicit positive byte budgets. Production mode keeps
at least 64 GiB untouched. Before each phase, the receipt records:

```text
volume_total_bytes
immediately_free_bytes
important_usage_available_bytes
estimated_reclaimable_bytes
build_peak_bytes
untouched_reserve_bytes
measured_at
expires_at
```

On macOS, important-usage capacity may include reclaimable space, but
immediately free space must still preserve the untouched reserve. An
inconsistent important-usage observation falls back to immediately free
bytes. Each observation lasts five minutes and authorizes only an attempt; it
is not proof that a later build completed or stayed below its operator-supplied
peak. A new observation is taken before the restored-provider copy and after
verification.

## Operator CLI

The production command requires the validated source catalog. Direct registry
files are accepted only by the Python API with `fixture_mode=True`.

```sh
python3 -m hapa_language.corpus_query_parity \
  --source-state-root /path/to/selected-state \
  --source-database /path/to/quiescent/corpus.sqlite3 \
  --output-root /path/to/separate/output-volume \
  --catalog data/wikidict/source-catalog.json \
  --acquisition-receipt /path/to/acquisition-receipt.json \
  --seal-authority docs/audits/2026-07-16-wikidict-six-language-seal.json \
  --baseline-peak-bytes <measured-v1-peak-budget> \
  --compact-peak-bytes <measured-v2-peak-budget>
```

The output directory must already exist and be owner-held. Successful outputs
are content-addressed seal and parity receipts below
`query-parity-receipts/`. The temporary v1/v2 databases are intentionally
deleted: they are rehearsal sidecars, not an activation request. A failure
publishes no parity receipt, attempts exact workspace cleanup, and reports a
cleanup failure instead of silently leaving unknown custody.

## Truth boundary

The runner proves physical and query-semantic parity for a sealed historical
title-alignment corpus. It does not prove lexical senses, translation
equivalence, expression absence, current WikiDict freshness, pedagogical
value, community review, or Card acceptance. Every query result remains
`accepted_for_teaching=false`, `lexical_equivalence_claimed=false`, and
discovery-ineligible.

No production-scale parity receipt was created while implementing this runner.
The focused tests use synthetic fixture bytes only. A real run still needs
operator-selected immutable source custody, measured peak budgets, sufficient
current capacity, and review of the resulting receipt before any separate
activation decision.

Run the bounded evidence with:

```sh
python3 -W error::ResourceWarning -m unittest -v \
  tests.test_corpus_query_parity tests.test_corpus_query_core
```
