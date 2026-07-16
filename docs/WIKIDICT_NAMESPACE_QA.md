# WikiDict namespace and quarantine QA

Status: implemented append-only corpus schema v3
Reviewed: 2026-07-16
Board Card: `hlang-wikidict-namespace-quarantine`

## Purpose and truth boundary

`hapa_language.wikidict_qa` is the source-QA boundary between the lossless
legacy WikiDict import and every later discovery, expression-opportunity, or
Card job. It classifies exact evidence; it does not edit, decode, normalize,
translate, reverse, merge, or repair a source row.

Legacy WikiDict did not retain numeric MediaWiki namespace. An unprefixed
legacy title therefore remains `unknown_namespace`; absence of an ASCII colon
does **not** establish namespace zero. Every legacy row remains ineligible for
discovery, gap analysis, and Card jobs, including rows that have no other
quarantine fact.

The separate modern numeric-namespace gate requires an explicitly preserved
non-negative integer. Only exact numeric namespace `0` passes that namespace
stage. Passing it does not by itself authorize discovery or a Card: remaining
entity, redirect, source, lexical-sense, usage-evidence, review, and candidate
gates still apply.

## Exact prefix policy

The non-main prefix registry is closed, versioned, and language-scoped for
English, Italian, Japanese, Chinese, Vietnamese, and Korean. Matching uses only
the exact UTF-8 bytes before the first ASCII colon (`U+003A`). The classifier
does not:

- trim leading or trailing bytes;
- case-fold;
- normalize Unicode;
- translate a namespace name;
- replace spaces with underscores or underscores with spaces;
- treat a full-width or other colon-like character as ASCII colon; or
- strip a prefix from the retained title.

An exact known prefix becomes `known_non_main_namespace_prefix`. Every other
ASCII-colon prefix, including empty, differently cased, decomposed, spaced, or
otherwise unknown bytes, becomes `unknown_colon_prefix`. Both are quarantined.
No-colon fields remain `numeric_namespace_absent` and unknown.

The registry is returned only as a defensive JSON copy. Its canonical digest
is stored in every terminal QA receipt, so changing the registry creates a new
policy identity rather than reinterpreting an old run.

## Append-only schema v3

Corpus migration v3 adds four immutable tables:

- `wikidict_qa_runs` — one terminal, deterministic receipt per exact import,
  policy version, and prefix-registry digest;
- `wikidict_namespace_quarantines` — endpoint-level exact-prefix facts;
- `wikidict_anomaly_facts` — endpoint-level literal `@@@u0026` occurrence
  facts; and
- `wikidict_reciprocal_disagreements` — exact pairs where an `A→B` title
  alignment and the corresponding `B→A` source return different exact titles.

Update and delete triggers preserve append-only history. Fact ordinals are
contiguous and bounded by the terminal receipt, preventing facts from being
appended after the run closes. Composite foreign keys bind the QA run to its
terminal parser import, dataset, and deterministic import digest. The migration
also adds indexes for import closure, namespace/reason queries, reciprocal
membership, and source-order keyset traversal. Two small partial candidate
indexes contain only rows with an ASCII-colon endpoint or the exact corrupt
placeholder status, so a repeated full audit does not rescan every source row
for those sparse checks. Reciprocal re-derivation reuses the parser's
file/source-digest index without duplicating millions of title bytes.

Two read-only views expose the gate:

- `wikidict_legacy_row_gate` returns every physical legacy row with separate
  namespace and QA status plus literal zeroes for discovery, gap-job, and
  Card-job eligibility;
- `wikidict_qa_reason_facts` unions namespace, placeholder, within-file source
  conflict, and reciprocal disagreement reasons. Unknown namespace is
  intentionally absent from this union and has its own explicit bounded API.

The QA transaction stages facts in temporary tables, computes a deterministic
fact digest and report counts, verifies that protected corpus tables did not
change, inserts the terminal run, publishes the exact facts, and verifies the
closed receipt before commit. A SQLite authorizer is active for that
transaction: temporary staging writes and inserts into the four QA tables are
allowed; updates/deletes of QA rows and every other main-schema mutation are
denied. Before-insert conflict guards cover every QA unique identity so SQLite
`REPLACE` cannot turn an authorized insert into an implicit delete/reinsert.
Count comparisons are a second boundary proof, not the primary write control.
A failure rolls back the entire QA run. Repeating the same import returns the
identical verified receipt.

## Reporting contract

The receipt reports these dimensions separately; they are not presented as a
single README-derived total:

- physical rows;
- classified namespace-zero rows (always zero for legacy);
- namespace-quarantined rows;
- known non-main namespace rows;
- unknown ASCII-colon prefix rows;
- no-colon, unknown-namespace rows;
- the union of all quarantined rows;
- placeholder fact, row, and occurrence counts;
- reciprocal disagreement groups and distinct member rows; and
- discovery, gap-job, and Card-job eligible rows (all zero for legacy).

Counts can intentionally overlap across orthogonal dimensions. For example, an
unprefixed row with a corrupt placeholder is still unknown-namespace and is
also quarantined by its anomaly fact.

The earlier pinned-source audit found 18,882,228 physical rows, 740 rows with
1,135 literal `@@@u0026` markers, and 698 reciprocal disagreement groups /
1,396 member rows. Legacy classified namespace-zero rows and all three job
eligibility counts must remain exactly zero. Those are comparison oracles for the
full-corpus QA run, not values fabricated into code. The QA runner recomputes
its receipt from the exact imported rows.

## Query and audit

Each evidence branch has its own bounded API:

- `query_namespace_quarantines(...)`;
- `query_anomaly_facts(...)`;
- `query_reciprocal_disagreements(...)`;
- `query_source_conflicts(...)`;
- `query_unknown_namespace(...)`, the only explicit path for the potentially
  multi-million-row unknown set; and
- `query_legacy_gate(...)`.

All use `(file_import_id, line_number[, fact_ordinal])` keyset cursors and
source-order indexes. They return exact source bytes and digests; reciprocal
results return both exact member rows. No public branch sorts or paginates on a
content-hash identifier. `query_plan_audit()` runs `EXPLAIN QUERY PLAN` against
the actual API and re-derivation SQL, requires the intended indexes, and rejects
temporary B-tree sorting on public query paths.

Audit has two explicit tiers. `receipt_audit(...)` is the fast closure check:
it reconstructs the complete canonical receipt (including exact top-level and
nested keys, source authority, policy, limitations, zero output deltas, counts,
fact IDs, ordinals, and digest) from the stored facts and their referenced
source rows. `integrity_audit(...)` additionally re-stages namespace, anomaly,
and reciprocal candidates from every exact source row in the import, recomputes
deterministic IDs, counts, fact digest, and receipt, and performs bidirectional
expected-versus-stored fact-set comparison. A coordinated trigger drop, fact
deletion, count change, and recomputed receipt can pass the fast closed-receipt
check but still fails full source re-derivation.

Every verified WikiDict import must have exactly one receipt for the current QA
policy and exact prefix-registry digest. Empty QA, missing QA, and stale-only QA
make both the QA full audit and `CorpusStore.integrity_audit()` incomplete. Old
receipts may remain append-only for history, but never satisfy the current gate.

The classifier and QA runner never write `titles`, `title_observations`,
`directed_edges`, coverage projections, opportunities, opportunity scores,
triage inputs, Card inputs, learner/public ledgers, or external Hapa stores.

## Verification

```sh
python3 -W error::ResourceWarning -m unittest \
  tests.test_corpus_store \
  tests.test_wikidict_parser \
  tests.test_wikidict_namespace_qa
```

The focused suite covers populated v2-through-current-v4 migration with foreign keys on,
independent Japanese, Chinese, Vietnamese, and Korean exact localized-prefix
positives; unsafe-guess negatives; explicit numeric namespace zero; placeholder
occurrence preservation; reciprocal disagreements; source conflicts; exact
receipt reconstruction; source-order pagination and query-plan assertions;
authorizer mutation probes; stale-only failure; zero eligibility; terminal fact
sealing; and simple plus coordinated trigger-restored tamper detection. A
100,002-row scale probe exercises bounded APIs and full re-derivation. Fixture
success proves mechanics and custody; it does not prove linguistic, cultural,
community, or pedagogical truth.
