# Local corpus store

Status: implemented foundation schema v3
Reviewed: 2026-07-16
Board Card: `hlang-corpus-store`

Hapa Language keeps bulk dictionary and opportunity data in
`STATE_ROOT/corpus/corpus.sqlite3`. It is a dedicated SQLite database with its
own application identity and migration history. It is not the private learner
ledger, public event ledger, Card-plane spool, artifact vault, packaged Card
catalog, or a publication feed. One imported row never becomes one signed Hapa
event.

## Custody and identity

The database records dataset/snapshot manifests, source-file artifact digests,
final import receipts, titles, title observations, directed evidence edges,
rejects, coverage, expression opportunities, score vectors, minimized triage
inputs, and disposable projections. The content-addressed artifact vault at
`STATE_ROOT/artifacts` remains the canonical complete-file custody layer.
Schema v2 intentionally also materializes every WikiDict raw row and exact
field bytes in the corpus so bounded queries and line-level audits do not need
to parse a whole vault object. That duplicates roughly 579 MB of source payload
before SQLite indexes and metadata, and a full-data backup must account for
both stores rather than treating corpus rows as digest-only references.

A title identity binds its normalized language tag and exact original UTF-8
bytes with a length-delimited, domain-separated SHA-256 identifier. The store
retains the original display string, its exact UTF-8 bytes and SHA-256, its
derived NFC text, and derived NFC/search aliases independently. NFC, case
folding, transliteration, segmentation, and future language-aware adapters are
search aids. They never replace source identity. Composed and decomposed
Unicode spellings may therefore share a search alias while remaining two
inspectable source forms.

## Schema and deterministic projections

Schema v1 contains immutable evidence tables for datasets, files, import
receipts, titles, observations, directed edges, rejects, and canonical
expression opportunities. Opportunity rows preserve the complete closed v1
contract: directed pair, exact source-sense version, target realization,
snapshot and signal lineage, separate lexical/usage/counterevidence channels,
open evidence obligations, review/publication boundaries, and extensions.
Forbidden truth states and unknown authority fields fail before persistence.
Score evidence is immutable per policy version; selecting a different current
policy is an explicit compare-and-set. Private triage inputs likewise require
contiguous compare-and-set versions. Coverage and the `opportunity_current`
queue are rebuildable projections. The corpus stores no raw learner attempt,
profile, recording, private note, or public outbox event.

Migrations are ordered in code. `schema_migrations` records the SHA-256 of the
exact migration script, and startup rejects a foreign application ID, a future
version, an incomplete history, or a changed migration digest before adopting
the database. First-open migration is serialized across processes. Rebuild
digests stream canonical primary-key-ordered rows inside one SQLite snapshot;
they do not depend on SQLite row IDs, insertion order, concurrent commits,
wall-clock time, floating point arithmetic, or filesystem bytes.

Required indexes cover language/title and alias lookup, directed pair/source
lookup, source and target neighborhoods, pair/method opportunities, and current
pair/method/triage score queues. Internal query helpers enforce a maximum page
size of 500. Later UI/API/CLI Cards add cursors and managed jobs over these same
bounded primitives.

Schema v2 adds the frozen-WikiDict lossless import boundary. Immutable
`import_authorities`, `file_imports`, and `source_rows` bind a terminal
acquisition receipt to exact artifact bytes, source revision, license, Git blob
identity, path, artifact authority, direction, format, raw records,
first-duplicate and conflict lineage, source anomalies, and semantic
quarantine. The v1-to-v2 upgrade verifies the exact v1
schema digest before applying only the pending migration in the same immediate
transaction. See [WikiDict legacy lossless import](WIKIDICT_LEGACY_IMPORT.md).
The terminal receipt enumerates every data, LICENSE, and README file, so the
audit binds the complete verified inventory rather than treating rights
evidence as an unaudited count.

Schema v3 adds the append-only legacy namespace/quarantine gate. Terminal
`wikidict_qa_runs` close over exact-prefix, placeholder, reciprocal-disagreement,
and eligibility facts without changing `source_rows`. Legacy rows never become
namespace zero: exact known non-main and unknown ASCII-colon prefixes are
quarantined, while no-colon rows remain unknown namespace. The read-only row
gate reports zero discovery/gap/Card eligibility for every legacy row. A
separate modern helper accepts only an explicitly preserved numeric namespace
zero into the next QA stage; namespace alone never authorizes a Card. See
[WikiDict namespace and quarantine QA](WIKIDICT_NAMESPACE_QA.md).

The corpus full audit requires exactly one receipt for the current QA policy
and exact prefix registry for every verified WikiDict import. Missing, empty,
or stale-only QA is incomplete. The full tier independently re-derives exact
facts from source custody; public evidence queries use indexed source-order
keyset cursors, with unknown namespace available only through its explicit
bounded branch.

Legacy namespace is unknown. These rows do not populate `titles`, reuse the
older global `titles.namespace` column, or create `directed_edges`. Bounded
source-row reads return exact BLOB identity together with separately derived
text, NFC, and search forms.

Duplicate and reciprocal/conflict audit paths use explicit file/raw and
file/source/target indexes. A 100,002-row regression completed the full audit in
4.02 seconds on the release machine, guarding the prior-line lookup against
quadratic growth.

## Safety and failure behavior

The state, corpus directory, database, and WAL/SHM/journal entries are checked
without following their final path component. The live store pins the state,
corpus-directory, and database inodes; database replacement is an offline-only
operation. Database and sidecar files must be owner-held regular single-link
files. Owner modes are repaired through verified entries to directory `0700`
and file `0600`; a rejected foreign database has its original main/sidecar
modes restored. SQLite foreign keys are enabled, journal mode is WAL,
`synchronous` is FULL, and writes use an immediate transaction. Symlink,
hardlink, FIFO, replaced-root/database, foreign/future database,
migration-digest, and integrity failures stop without adopting the selected
database.

An integrity audit reads one consistent snapshot and checks SQLite and foreign
keys, migration identity, exact source-row/file/import reconstruction and
receipts, exact title byte/hash/NFC and alias identities,
canonical opportunity proof, immutable score digests, coverage identity, and
projection content, source freshness, algorithm, and row count. It counts all
errors but retains at most 100 labeled samples, so systemic corruption cannot
create an unbounded in-memory report. The query-plan audit proves each bounded
critical query is anchored to its declared index. Tests build thousands of
synthetic titles and prove the private/public ledger files remain byte-for-byte
unchanged.

## Backup boundary

Backup v2 deliberately excludes `STATE_ROOT/corpus` and all artifact bytes. A
v2 database bundle is therefore not a full language-foundation backup. Do not
copy the live SQLite file as a substitute: committed WAL content may be
omitted. The later full-data backup-v3 Card must take a consistent SQLite
snapshot and include every required artifact, catalog, license/README,
manifest, import/QA/diff record, and applicable private decision before any
surface may say the six-language foundation is fully backed up.

## Verification

```sh
python3 -W error::ResourceWarning -m unittest \
  tests.test_corpus_store tests.test_wikidict_namespace_qa
```

The suite covers concurrent fresh/reopen, populated-v1 migration, populated-v2
to v3 migration, migration hashes and
rollback, foreign/future/tampered refusal without mode drift, path and inode
containment, descriptor cleanup, exact Unicode byte identity, canonical truth
guardrails, immutable evidence, score/triage compare-and-set behavior,
snapshot-consistent deterministic rebuilds/digests, bounded integrity reports,
index plans, bounded queries, clean-wheel cross-process reopen, and ledger
isolation.
