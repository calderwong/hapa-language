# WikiDict legacy lossless import

Status: implemented parser foundation
Reviewed: 2026-07-16
Board Card: `hlang-wikidict-parser`

The frozen WikiDict seed crosses into the corpus only through
`hapa_language.wikidict_parser`. The public entry point accepts a verified
acquisition manager, the co-located `CorpusStore`, and an acquisition job ID.
It has no caller URL, path, digest, language, direction, or row-format option.
For the release catalog, all 27 data-file authorities come from the validated
source catalog and must close exactly over the verified acquisition receipt.
Bounded test fixtures require a separate explicitly test-only contract and are
rejected by the public entry point.

## Truth boundary

The parser preserves WikiDict's 20 directed pair files and seven monolingual
wordlist files. It does not create a reverse row, transitively close a graph,
repair an entity, trim text, normalize identity, choose English as a pivot, or
infer an unavailable Vietnamese/Korean target repository. The legacy target
gaps remain `vi` and `ko`.

Legacy files did not retain numeric MediaWiki namespace. Every imported row is
therefore `unknown_namespace` and `namespace_review_required` unless an
orthogonal source anomaly or source conflict quarantines it. This Card writes
zero `titles`, `title_observations`, and `directed_edges`. The later namespace
Card owns eligibility; it may not reinterpret the old global
`titles.namespace` field as authority for these rows. A title alignment remains
`interwiki_title_alignment_only`, never lexical equivalence.

## Exact parser contract

- Reads are at most 64 KiB and one row payload may be at most 1 MiB.
- Pair records contain exactly one ASCII tab and two non-empty fields.
- Wordlist records contain one non-empty field and no tab.
- UTF-8 is strict. NUL, CR, CRLF, blank rows, invalid UTF-8, extra fields, and
  an actual UTF-8 signature at absolute file offset zero fail the complete
  import transaction.
- One optional unterminated final record is accepted and recorded explicitly.
- `raw_row_bytes`, exact field bytes, byte offset, line number, SHA-256, and LF
  termination are retained. Reconstructing rows reproduces the artifact digest
  and byte length.
- Embedded U+FEFF is content, not a file signature. U+200B and U+00AD are also
  preserved exactly. Derived NFC and search forms are exposed separately by a
  bounded corpus query and never replace byte identity.

The historical July 16 closure audit reported that its 579,179,529-byte pinned oracle measured 18,882,228 rows:
7,602,720 pair rows and 11,279,508 wordlist rows. Its maximum row payload is
480 bytes; every file has terminal LF. The audit found 44 duplicate extras and
no within-file pair source conflict. Duplicate identity is file-local. The two
English wordlist shards have no cross-shard overlap in this pinned closure;
future shard sets require an explicit snapshot-wide duplicate policy rather
than silently changing this parser's identity rule.

## Corruption and conflict facts

Exact duplicates point to the first identical physical line. A pair source
associated with more than one exact target within one file quarantines every
row in that source group, including exact duplicates; arrival order never
selects a winner. Classification and conflict digests are deterministic and
disk-backed during staging.

That historical pinned real-data audit also found 740 Italian-target rows containing 1,135
literal `@@@u0026` placeholder markers. Those bytes are retained unchanged and
receive the orthogonal anomaly fact `corrupt_placeholder_u0026`. They are
semantically quarantined, never entity-decoded or changed to `&`. The 43,455
ordinary literal ampersands remain ordinary content. Receipt digests bind the
exact anomaly positions, duplicate/conflict classification, and union
quarantine count.

## Atomic custody and replay

Corpus schema v2 adds immutable `import_authorities`, `file_imports`, and
`source_rows`. Composite foreign keys and insert guards bind the import run,
dataset snapshot, acquisition receipt, file SHA-256/bytes, Git blob SHA-1,
source path, catalog artifact ID, source revision, license, semantic status,
direction, and format. The artifact vault yields a borrowed verified descriptor
under its lock; the parser hashes those same streamed bytes again as both
SHA-256 and `blob <length>\0<bytes>` Git SHA-1 before commit.

One `BEGIN IMMEDIATE` contains disk-backed temporary staging, classification,
dataset/file registration, terminal receipt, authority, file receipts, and all
source rows. A malformed row, crash, custody mismatch, or failpoint rolls the
whole import back while preserving preexisting corpus data. An exact retry is
idempotent. A dedicated owner-only import lock serializes concurrent importers
for the full transaction, independently of SQLite's shorter busy timeout, and
same-job contenders return the same custody receipt. Parser rows never enter
the private learner ledger, public event ledger, or Card-plane outbox.

`dataset_id`, `import_run_id`, file/import IDs, source-row IDs, file receipts,
and `import_digest` are deterministic content/parser identities. The
timestamp-bearing acquisition `receipt_sha256` is the only field excluded from
`import_digest`; snapshot, source manifest, every file identity, parser policy,
and classification remain included. The complete import receipt retains that
acquisition digest, `import_runs.receipt_sha256` hashes the complete receipt,
and `import_authorities.acquisition_receipt_sha256` binds exact custody.
Consequently, two fresh states acquiring the identical snapshot share content
IDs and `import_digest` while their custody-specific receipt SHA values differ.

The corpus integrity audit reconstructs each file, rechecks raw/field hashes,
Git object IDs, offsets, line endings, row IDs, first-duplicate pointers,
conflict groups, anomaly truth, semantic quarantine, file/dataset authority,
file receipts, aggregate receipt, and acquisition authority. The parser obtains
the exact receipt object whose digest was verified under the acquisition lock;
a self-consistent receipt replacement between verification and return fails
closed. It caps reported error samples while counting all detected errors.

## Verification

```sh
python3 -W error::ResourceWarning -m unittest \
  tests.test_artifacts tests.test_corpus_store tests.test_wikidict_parser
```

The fixture suite covers strict malformed input, read and row boundaries,
embedded format characters, exact reconstruction, duplicate/conflict
precedence, placeholder quarantine, derived forms, public selection closure,
v1-to-v2 migration and rollback, descriptor lifecycle, deterministic reimport,
fresh-state content identity versus custody identity, long-held concurrent
import, crash rollback, sealed catalog authority, verified-receipt replacement,
foreign-key custody, Git blob lineage, restored-schema integrity tamper
detection, and learner/public ledger isolation. Fixture success proves parser
mechanics and custody; it does not claim lexical, cultural, community, or
pedagogical truth.


## Source custody review — 2026-10-22

The parser now recomputes Git blob SHA-1 over the same descriptor-read chunks
as SHA-256 and refuses either identity mismatch before commit. The new negative
fixture injects an internal post-verification lineage defect; it is not a new
caller-supplied selection option. The complete transaction must roll back.

The current review uses only bounded synthetic local Git/SQLite fixtures. It
does not reacquire or import the historical 27-file/18.9-million-row closure,
activate a corpus, resume a worker, or requalify lexical or teaching truth.
The exception failpoints called “crash” in the unit suite exercise transaction
rollback, not OS process death. Concurrency cases use bounded Python threads;
they do not independently prove simultaneous-process recovery. Public importer
means the closed Python-module entry point, not a newly exposed HTTP/UI/CLI
feature. Bulk import lifecycle, real-data throughput, backup, namespace eligibility
and the later language-science/teaching pipeline retain their separate gates.
