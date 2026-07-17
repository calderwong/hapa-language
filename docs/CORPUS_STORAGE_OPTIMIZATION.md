# Canonical corpus storage optimization

Status: the real baseline, deferred-open proof, verified offline v5 candidate,
and verified same-device isolated clone restore are recorded. The candidate has
not been activated over the real historical corpus.

SQLite remains the canonical local corpus. Elasticsearch, Redis, and Overwind
serve different bounded workloads; none is a replacement for exact local
source custody. Storage optimization therefore starts with measured SQLite
pages and removes only rebuildable duplication whose query and recovery parity
can be proved.

## Real baseline

The read-only receipt
[2026-07-16-corpus-storage-baseline.json](audits/2026-07-16-corpus-storage-baseline.json)
was measured against the historical corpus database on the same APFS volume
used for current-refresh staging. The receipt binds the exact file/page and
artifact accounting shown below, but does not itself assert a corpus row count
or full-database content digest.

| Account | Bytes | Meaning |
| --- | ---: | --- |
| SQLite database | 49,051,172,864 | file length and allocated file blocks |
| SQLite indexes | 28,983,218,176 | 7,075,981 live pages |
| SQLite tables | 20,067,885,056 | 4,899,386 live pages |
| SQLite freelist | 0 | no currently reusable database pages |
| WAL | 0 | measured checkpointed |
| SHM | 32,768 | live WAL coordination sidecar |
| Immutable artifact vault | 579,257,189 | 67 exact source/metadata files |

The database-to-artifact logical ratio was 84.6795×. This is a schema/index
amplification finding, not an APFS unique-space claim. POSIX allocated blocks
cannot prove clone- or snapshot-exclusive extents, so both the receipt and UI
must keep `unique_extent_bytes` unknown unless a future owned macOS helper can
prove it.

The largest measured objects were:

| Object | Kind | Bytes |
| --- | --- | ---: |
| `source_rows` | table | 16,722,059,264 |
| `source_rows_pair_source_idx` | index | 4,664,717,312 |
| `source_rows_file_raw_idx` | index | 4,018,475,008 |
| `wikidict_namespace_quarantines` | table | 3,344,736,256 |
| `source_rows_import_class_idx` | index | 2,977,320,960 |
| `sqlite_autoindex_source_rows_2` | unique index | 2,619,400,192 |
| `sqlite_autoindex_source_rows_1` | primary-key index | 2,572,337,152 |
| `source_rows_file_line_idx` | index | 2,497,327,104 |
| `source_rows_file_source_target_idx` | index | 2,025,549,824 |

## Safe first migration

Corpus schema v5 drops
`wikidict_namespace_quarantines_run_row_idx`. Its exact key order,
`(qa_run_id, source_row_id, field_role)`, duplicates the unique constraint's
`sqlite_autoindex_wikidict_namespace_quarantines_3`. Each occupied exactly
1,365,716,992 bytes in the real v4 database.

All bounded namespace/gate lookups now explicitly use the surviving unique
index. The migration changes no source row, constraint, stable content ID,
source byte, lexical evidence, or query order. It does change the schema
version and digest, migration history, physical page accounting, and all later
storage receipts. Focused migration, 100,000-row query-plan, namespace QA,
foreign-key, integrity, and result tests must pass before a real activation
claim.

Dropping the duplicate makes 333,427 pages reusable inside the database. It
does not shrink the file by itself. A later `VACUUM INTO`/atomic replacement
may reclaim those file blocks only after capacity, full backup, isolated
restore, query parity, crash interruption, and rollback gates pass. The
estimated pre-vacuum page reduction is 1,365,716,992 bytes; it is not a measured
post-migration receipt.

## Activation and rollback gate

The 46 GB measured corpus has not been rewritten by the baseline audit. Schema
v5 is operator-gated for an existing corpus: an ordinary `CorpusStore` open
continues to serve the compatible v4 schema and leaves the duplicate index in
place. Only an explicit `activate_storage_optimization=True` maintenance open
may apply v5, and it must be used only inside the gated procedure below.

The bounded historical-corpus proof is recorded in
[the deferred-open audit](audits/2026-07-16-corpus-v4-deferred-open.json). A
normal open retained schema v4 and the duplicate index while preserving the
main database device, inode, length, mtime, ctime, and schema metadata. It did
not run a content scan, apply v5, compact, or activate a replacement.

`stage_corpus_compaction` now implements the pre-activation portion of this
procedure without mutating the canonical path. It requires a live,
content-addressed capacity receipt on the same filesystem and consumes the
approved accounting fields:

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

The stage independently requires immediately free space to preserve the
untouched reserve. A zero-WAL immutable snapshot budgets three logical snapshot
upper bounds plus that reserve. An online backup additionally reserves one
full logical database of WAL-growth headroom. The gate rechecks immediately
free space and the reserve before rollback creation, staged copy, `VACUUM
INTO`, and the final source probe; concurrent capacity loss fails closed and
removes only the new session.

Caller timestamps cannot authorize or backdate the work: receipt liveness and
operation times use the process wall clock. One persistent read-only observer
binds the source application/schema version, data version, page and freelist
state, journal mode, main-file identity/SHA-256, and hashed WAL state before and
after staging. A second complete source report must match the retained rollback
report. WAL-only commits therefore invalidate the attempt even when the main
file SHA-256 is unchanged. A stable transient SHM is tolerated for the
immutable path only while WAL and rollback-journal logical bytes remain zero.

The workflow obtains either an online SQLite backup or the guarded immutable
copy, normalizes only the staged snapshot out of WAL mode, applies v5 only to
another staged copy, checks integrity, foreign keys, migration custody, full
table-content fingerprints, and the bounded namespace query probe, then
creates a separate candidate with `VACUUM INTO`. Candidate and rollback files
are mode `0600`, single-link, SHA-256-bound, fsynced, and retained with a sealed
receipt. The staging-root directory link is also fsynced.

`verify_compaction_session(session_directory)` is the repeatable read-only
custody check for a retained success. It accepts only the exact private session
layout, validates the persisted sealed receipt, recomputes both full-file
SHA-256 values, repeats integrity and foreign-key checks, and independently
rebuilds the bounded content and query reports for the rollback and candidate.
It repeats only the retained rollback/candidate reports; it does not repeat the
original live-source probe. It returns a strictly validated, locator-free
verification receipt bound to the compaction receipt. The API receives no
production locator, attempts no production write, and does not inspect current
activation state; `receipt_activation_status` is only the sealed stage
receipt's historical statement.

Verification, clone restore, and cleanup cooperate through one sibling
`O_EXCL` operation lease. The directory and all retained files are recorded at
the opening boundary; the receipt is read through a bounded no-follow file
descriptor; and the receipt, rollback, and candidate are semantically reread
or rehashed at the final boundary. The lease serializes these public APIs, but
it cannot exclude a separate same-owner process that ignores the lease and
mutates then restores bytes between observations. Receipts therefore say
`cooperative_source_session_operation_lease_held=true` and
`noncooperative_same_owner_mutation_excluded=false`. A real proof window must
manually quiesce access to the retained session.

A process crash can leave the sibling lease behind. That stale lease continues
to block every public verify/restore/cleanup API by design; none guesses that a
lease is stale or auto-clears it. Recovery is an explicit operator procedure:
quiesce all session users, establish that no operation still owns the lease,
verify the lease is the expected owned single-link mode-`0600` regular file and
that the retained session still has its exact custody layout, then remove only
that lease and fsync its parent directory. If any fact is uncertain, preserve
the lease and session for review.

`verify_compaction_clone_restore(session_directory, restore_root,
operation_id=...)` creates a private same-device isolated restore and calls
macOS `clonefile(2)` directly. A missing or failed syscall, cross-device
target, hardlink, symlink, copy-shaped transport result, shared inode, link
count other than one, mode other than `0600`, digest mismatch, or full
`_database_report` mismatch fails closed. There is no command-line copy and no
byte-copy fallback. Fresh operation-specific capacity receipts are required
before clone, after clone, and after verification. Each records total volume,
immediately free, important-usage available, estimated reclaimable, build
peak, untouched reserve, measurement time, and expiry; the immediate-free
reserve gate must pass while live at every phase.

The sealed restore receipt is path-redacted, includes start/completion/duration
and named observation-boundary evidence, and is reread after persistence.
Successful clone custody remains until
`cleanup_compaction_restore_session(...)` verifies the exact receipt and bytes;
failure cleanup is limited to the newly created restore directory. An APFS
clone is same-device copy-on-write recovery evidence only: it is not
independent storage, device-loss protection, or a full-data backup.

The receipt always says activation was not executed. It provides explicit
operator and rollback steps but exposes no automatic swap. Failed staging
removes only the new session directory; successful staging remains retained
until an operator decision. Logical file bytes are measured, while APFS unique
extent bytes remain unknown and unclaimed.

Activation additionally requires quiescing every reader and writer, a non-busy
TRUNCATE checkpoint, closing the checkpoint connection, absence of WAL, SHM,
and rollback-journal sidecars, a fresh logical snapshot that matches the sealed
rollback report, and a fresh capacity observation. Those gates are an operator
plan; the staging API cannot perform the swap.

## Real staging result

The dated [real compaction staging audit](audits/2026-07-16-corpus-v5-compaction-stage.md)
records one successful immutable staging run. The 49,051,172,864-byte v4 source
and rollback share exact schema/content/query custody. The verified v5
candidate is 44,611,334,144 bytes, a prospective 4,439,838,720-byte (9.05%)
logical reduction. All 23,769,868 content rows match at SHA-256
`acdaf278381a4aae51097eba9a668292d81e0731f366f8f587a4d3b308b9f865`;
the namespace query digest also matches, integrity is `ok`, and foreign-key
violations are zero.

The source main bytes, SQLite generation, zero-byte WAL digest, and final
logical probe remained unchanged. Four live capacity checks preserved the
untouched reserve. Receipt
`91427405d543186dced6002f4cbbb82a97af5894ee486d431e579bac2edba78f`
retains a mode-0600 rollback and candidate but reports
`operator_required_not_executed`. Therefore the measured file-length delta is
not production space reclaimed, and no APFS unique-extent claim is made.

The later [independent retained-session verification](audits/2026-07-16-corpus-v5-independent-session-verification.md)
recomputed both full-file hashes and both complete SQLite reports in a separate
read-only process. Over 23,769,868 rows, its integrity, foreign-key, content,
query, schema, index, mode, link, and closed-layout observations exactly
matched the stage receipt. That 26-minute pass is temporal in-place custody
evidence only; it made no copy and therefore did not by itself prove restore,
rebuild, activation, or independent-device custody.

The subsequent [real isolated clone-restore audit](audits/2026-07-16-corpus-v5-isolated-clone-restore.md)
records the completed recovery proof. A new 44,611,334,144-byte file was
created through the macOS `clonefile(2)` syscall with no byte-copy fallback.
It has a distinct inode, one link, mode `0600`, and the candidate's exact
SHA-256. Its full SQLite integrity, foreign-key, schema, 23,769,868-row content,
and bounded query reports exactly match the sealed candidate. Three fresh
capacity observations kept the approved 64 GiB reserve intact; immediately
free space remained above 159 GB throughout the clone and verification run.

That retained restore clears the same-device restore and practical staging
capacity gates. It is deliberately not described as a full backup: copy-on-
write blocks on the same APFS device do not protect against device loss, and
the run did not restore the full application-state bundle. It also received no
production locator, checked no activation state, and made no production write.

The [candidate storage accounting audit](audits/2026-07-16-corpus-v5-candidate-storage.md)
then walked the v5 `dbstat` object-page map read-only. The candidate has 77 index objects
using 24,543,375,360 bytes, down 4,439,842,816 index-page bytes from v4, while
its 4,899,386 table pages and 20,067,885,056 table-page bytes are unchanged.
One additional 4,096-byte internal page reconciles the index delta to the exact
4,439,838,720-byte file reduction. This completes candidate-side logical,
allocated, page, table, and index accounting; APFS unique extents remain
unknown and no production bytes are claimed as reclaimed.

A real compaction activation must still:

1. quiesce writers and verify WAL checkpoint plus database identity;
2. retain an exact pre-migration database or verified full-data backup;
3. apply the migration to a staged copy or managed open;
4. run foreign-key, integrity, schema-digest, corpus-digest, namespace-QA, and
   exact/prefix/pair/neighborhood/reciprocal/cycle parity checks;
5. measure logical, allocated, freelist, table, index, WAL, peak-build, backup,
   restore, and rebuild bytes/times again;
6. activate atomically only if every gate passes, retaining the sealed
   rollback, candidate, and verified isolated restore through post-swap review.

Failure leaves the previous corpus authoritative. A successful index drop is
still only a storage optimization; it does not establish current WikiDict
freshness, lexical equivalence, a language gap, or teaching acceptance.

## Compact local query plane v2

The rebuildable legacy query sidecar now has an additive compact-v2 profile.
It lifts invariant namespace, semantic-status, evidence-source, discovery-
eligibility, and uncertainty values from every `entries` row into one closed,
receipt-bound metadata policy. The builder fails if a source row disagrees
with that policy; the reader reconstructs the exact v1 public fields and
recomputes the unchanged stable row/content identity before serving a query.
The public schema, receipt, and user-version aliases plus the builder default
remain v1. Compact v2 requires an explicit `QUERY_STORAGE_PROFILE_V2` selection,
uses a separate content-addressed path, and is not production-active.

The compact receipt omits mutable whole-corpus and wall-clock build fields. It
binds a literal-pinned canonical DDL fingerprint and a closed SQLite runtime
record: library version, source ID, and sorted compile options. The derived
runtime-profile digest is part of both v2 index and external-receipt addresses,
so a runtime change selects a separate rebuild location instead of colliding
with an older runtime-specific artifact. Focused v1/v2 fixtures
prove rebuild-byte and receipt determinism only for identical sealed
fixture/input bytes, the same query-core implementation, and the same bound
SQLite runtime. They also prove bounded result and plan parity, rehashed
schema/metadata tamper rejection, invariant-drift rejection, coexistence, and
lower `dbstat` row payload. Frozen-v1 compatibility is exercised with an
independent pre-v2 fixture writer; that evidence does not cover every historic
SQLite runtime or unrecorded v1 variant.

The closed index directory contains only `index.sqlite3` and `receipt.json`.
The database and receipt members and the completed stage are fsynced before
atomic publication, the final directory's immediate parent is fsynced after
rename, and the external receipt uses a deterministic fsynced temporary plus
exclusive hard-link publication. Retry repairs missing or partial derivative
receipts from a verified final index, closes an interrupted link, and re-fsyncs
a matching file and parent; a different valid receipt fails as a conflict.
Existing finals must bind the exact requested profile, schema, content, slice,
custody, and address. This is not an ancestor-directory durability claim.

At 18,882,228 rows, the removed invariant strings represent an analytical
2.60--2.66 GiB of raw payload before SQLite record/page overhead. No real-scale
sidecar build was run, so no production file or APFS reduction is claimed.
Production consideration remains gated on an 18.9-million-row build and
measurement, full pagination and full scans, explicit pagination or treatment
of bounded/unpaginated graph queries, supported-runtime portability, and a
full-data backup/restore rehearsal that covers the nested v2 sidecar and
external receipt. This
advances the repeated-status and active-plane portion of the storage Card
without mutating the canonical v5 corpus, retained sessions, production
routing, or activation state.

## Next compaction candidates

The remaining amplification is dominated by exact row custody and repeated
wide keys. Future migrations may reference immutable artifact ID plus byte
offset/length instead of duplicating raw row bytes, encode SHA-256 values as
32-byte blobs, dictionary-code remaining language/status values, and more
fully separate cold QA evidence from eligible active query structures. Each
change must reconstruct the exact prior row and preserve stable identities and
canonical digests before the original representation can be retired.
