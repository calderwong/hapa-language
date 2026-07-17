# Corpus query production-parity runner

The runner holds one renewable device reservation from before seal
regeneration through cleanup. Caller-provided peak estimates are floors, not
authority: the effective peak is at least three immutable source-database
copies plus 1 GiB for SQLite primary/VACUUM and restored-provider transients.
SQLite progress and bounded restore-copy callbacks enforce the workspace peak
and untouched reserve continuously. All production jobs use the stable
owner-private `~/.hapa-language-capacity-control` root, outside immutable source,
mutable output, and replaceable application state. A deployment can set
`HAPA_LANGUAGE_CAPACITY_CONTROL_ROOT`; the CLI's `--capacity-control-root` is
the explicit test/custom-deployment override. Source, output, and control roots
are checked as mutually disjoint before a workspace or ledger can be created.
The exact external database, acquisition receipt, seal authority, and source
catalog/fixture registry are canonicalized and checked against both output and
control roots in both containment directions as well.
See
[Device-scoped capacity reservations](CAPACITY_RESERVATIONS.md).

Status: implementation and bounded fixture evidence complete; the first real
18,882,228-row baseline attempt failed closed during `VACUUM` and is not a
parity pass

Reviewed: 2026-07-17

## Production rehearsal evidence behind the capacity budget

The 2026-07-17 baseline rehearsal proved that the former caller estimate of
51,539,607,552 bytes could not be treated as authority. During `VACUUM`, the
visible `index.sqlite3` occupied 56,290,861,056 bytes while a writable,
unlinked SQLite `etilqs_*` temporary file occupied another 39,832,449,024
bytes and was still growing. At least 96,123,310,080 operation-owned bytes
therefore existed at the same time. Immediately free space fell from 89 GiB to
52 GiB and crossed the 64 GiB untouched reserve, so the worker was terminated
fail closed.

Guarded cleanup hashed and deleted the remaining 56,290,861,056-byte tree. Its
cleanup receipt begins `c386bb4c`, its tree digest begins `0a738b22`, and
immediately free space returned to 141 GiB. These observations are why the
runner now derives a minimum budget of three source copies plus 1 GiB, counts
both visible workspace allocations and newly writable process file
descriptors, and stops at a pre-reserve guard instead of waiting to cross the
reserve. The regression test opens, unlinks, writes, and synchronizes an exact
`etilqs_*` file and proves that its allocated blocks are charged to the
operation peak.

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
reserve_guard_bytes
measured_at
expires_at
```

On macOS, important-usage capacity may include reclaimable space, but
immediately free space must still preserve the untouched reserve. An
inconsistent important-usage observation falls back to immediately free
bytes. Each observation lasts five minutes and authorizes only an attempt; it
is not proof that a later build completed or stayed below the effective peak.
The five-second runtime check aborts at the pre-reserve guard (72 GiB for the
64 GiB production reserve), while newly opened writable file descriptors catch
unlinked SQLite temporary allocation. A new observation is taken before the
restored-provider copy and after verification.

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

Seal and parity receipt publication each has a forced capacity check before
and after the exclusive write. Both newly created names remain reversible
until the shared reservation closes durably. A late check or close failure
removes only receipts created by that run and removes an otherwise-empty
receipt directory. Publication, workspace, source-close, or release cleanup
failure preserves the original typed cause and reports typed cleanup evidence.
An interrupted hard-link publication is readable only as the exact canonical
mode-`0600` receipt plus one same-parent, same-inode
`.receipt-stage-<32 lowercase hex>` alias. The alias is preserved to avoid a
final stat-to-unlink race; extra, mismatched, replaced, or noncanonical aliases
fail closed.

## Truth boundary

The runner proves physical and query-semantic parity for a sealed historical
title-alignment corpus. It does not prove lexical senses, translation
equivalence, expression absence, current WikiDict freshness, pedagogical
value, community review, or Card acceptance. Every query result remains
`accepted_for_teaching=false`, `lexical_equivalence_claimed=false`, and
discovery-ineligible.

No production-scale parity receipt was created while implementing this runner.
The first real attempt failed closed as described above; it did not complete a
baseline or publish a receipt. The focused tests use synthetic fixture bytes
only. A successful real run still needs operator-selected immutable source
custody, sufficient current capacity, and review of the resulting receipt
before any separate activation decision.

Run the bounded evidence with:

```sh
python3 -W error::ResourceWarning -m unittest -v \
  tests.test_corpus_query_parity tests.test_corpus_query_core
```
