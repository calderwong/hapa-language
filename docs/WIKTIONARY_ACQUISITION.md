# Exact core-six Wiktionary acquisition

Status: corrected 18-member custody mechanics; production bytes not acquired

Reviewed: 2026-07-17

Board Card: `hlang-wiktionary-core-six-acquire`

Hapa Language has one Wiktionary byte-custody boundary for the English,
Italian, Japanese, Chinese, Vietnamese, and Korean editions. It is a
restart-safe local custody mechanism, not an extractor, lexical database,
coverage result, or teaching source.

## Closed source authority

Production authority comes only from
`data/source-locks/wiktionary-core-six-20260701.json`. Each of six edition
relations pins three raw artifacts from the dated `20260701` directory:

1. the edition's raw `dumpstatus.json`;
2. the edition's raw dated `sha1sums.txt`; and
3. the edition's `pages-articles.xml.bz2`.

The closure is exactly 18 members: 169,059 publisher-metadata bytes plus
2,161,677,694 XML bytes, or 2,161,846,753 bytes total. Every raw metadata
object has an exact length and SHA-256 selection anchor; every XML has an exact
length and publisher SHA-1. Runtime callers cannot provide or override a URL,
mirror, `latest` alias, redirect, filename, checksum, language, member, or
destination path.

The XML job relation is not uniform:

| Edition | Locked dumpstatus job |
| --- | --- |
| English | `articlesdumprecombine` |
| Italian | `articlesdump` |
| Japanese | `articlesdump` |
| Chinese | `articlesdumprecombine` |
| Vietnamese | `articlesdump` |
| Korean | `articlesdump` |

The selected job must be `done` and contain the target filename exactly once.
Its root-relative URL is resolved only against `https://dumps.wikimedia.org`
and must equal the pinned full XML URL. Length and SHA-1 must match the source
lock. The SHA-1 manifest must contain exactly one matching target line. A
second job record, duplicate checksum line, conflicting URL, length, or digest
fails closed.

The lock records its original selection at `2026-07-17T04:19:00Z`. A separate
authorized metadata recheck completed during the `2026-07-17` audit between
`07:05:54Z` and `07:06:32Z`, with exactly 12 bounded requests to the pinned
official URLs: six raw `dumpstatus.json` objects and six raw dated SHA-1
manifests. All 12 responses were HTTP 200 at the requested URL without
redirect or content transformation. Their exact lengths, 169,059-byte
aggregate, SHA-256 values, and production semantic
parses matched this lock. Those metadata bytes were examined only in memory.
No file, vault, receipt, job, or runtime state was written, and no XML or
siteinfo object was requested. This is selection evidence, not an assertion
that any of the 18 production artifacts is in local custody.

Network access is denied by default. The sole accepted authority token is
`allow_exact_locked_wikimedia_https`, and it applies only to an `acquire` job.
The transport refuses redirects and requires the final URL to equal the lock.
It uses identity encoding and exact `Content-Length`. Raw metadata uses one
bounded, non-resumable GET. XML resume requires exact `206 Content-Range`, an
initial ETag and Last-Modified pair, unchanged validators on every continuation,
and `If-Range`; mixed-version partials are quarantined.

## Local custody flow

Each edition moves through this sequence:

1. Acquire and retain raw dumpstatus bytes; verify length, SHA-256, job status,
   and the job-to-XML relation.
2. Acquire and retain the raw SHA-1 manifest; verify length, SHA-256, and one
   exact target line.
3. Replay any existing XML partial through SHA-1 and SHA-256 and require its
   stored ETag/Last-Modified validators before resuming.
4. Read no more than the worker byte budget and never more than 8 MiB per
   transport read. Production defaults are 1 MiB reads and a 64 MiB worker
   step.
5. Fsync the partial and persist a validator-bound partial receipt.
6. At exact XML length, reject trailing compressed data, stream-verify bzip2
   and XML integrity, and compare publisher SHA-1.
7. Publish bytes to the owner-only local SHA-256 object store and write an
   immutable member receipt.
8. Rehash and reparse all three local artifacts without network access, then
   write one immutable edition-relation receipt.
9. Take the cohort-wide exclusive lock. Build the inventory only from a deep
   revalidation of all 18 artifacts and six relations, repeat the canonical
   deep verification immediately before cohort publication, publish the cohort
   receipt, and then repeat that same current-byte rehash plus metadata/XML
   semantic verification through the canonical reader. A failed
   post-publication pass removes the newly written cohort receipt before the
   seal returns an error.
10. Quarantine permanent URL, range, validator, encoding, length, parse, or
   digest failures. Only a validator-bound XML partial can survive a typed
   transient interruption; publisher metadata is never resumed.

The vault chooses every path below the application state root. Managed paths
must be real, owner-held, and non-symlink files and directories. Directories
are mode `0700`; files are regular and mode `0600`, normally single-link.
One recognized receipt-publication crash state is allowed: a canonical receipt
may have exactly one same-parent, same-inode, owner-held
`.receipt-stage-<32 lowercase hex>` alias with canonical bytes. Readers accept
and preserve that inert alias; extra, mismatched, replaced, or noncanonical
aliases fail closed as tamper. Opens and publications are anchored to checked
directory descriptors and revalidate inode/content identity across each
operation. The cohort lock excludes cooperative acquisition mutation while the
final deep barrier runs; hostile same-account process isolation is still
outside the prototype claim.
Status, API, CLI, and browser projections never disclose object paths or URLs.

No inventory or cohort receipt exists until all 18 artifacts and all six
relation proofs deep-verify in the same source-lock closure. Before sealing,
the vault enumerates its exact managed namespaces and rejects every unknown,
missing, or symlinked active-custody entry. Partials and quarantine must be
empty. The object set is the exact set of receipt-referenced SHA-256 values;
multiple artifact identities may correctly reference one CAS object, so CAS
deduplication is not misreported as a missing artifact. The closed inventory
binds each object's local SHA-256, every member/relation receipt digest, and
the zero-extra/zero-symlink enumeration result. The atomic 18-of-18 cohort
remains `queryable: false`,
`extraction_eligible: false`, `backup_verified: false`,
`promotion_allowed: false`, and not accepted for teaching or Card creation.

Synthetic tests have a different fixture lock ID, fixture lock schema, receipt
schema family, explicit `synthetic: true` marker, and
`wiktionary-acquisition-fixtures` storage root. Production receipts bind the
exact canonical source-lock digest and `synthetic: false`. Production status,
jobs, API, CLI, and browser surfaces open only the production root and cannot
admit fixture receipts. The production job backend independently requires the
canonical lock ID/schema/`LOCK_SHA256`, all four production receipt schemas,
`synthetic: false`, the exact 18-member/six-relation and byte closure, and a
cohort receipt returned from the matching `wiktionary-acquisition` vault.

## Capacity permission

Every worker phase records a fresh append-only observation with a five-minute
TTL. An `acquire` phase must additionally obtain the canonical device-scoped
shared reservation before it constructs the mutating acquirer. The reservation
covers the complete compressed custody closure, locked quarantine allowance,
and bounded I/O chunk while preserving the 64 GiB untouched reserve. It is
aggregated with current WikiDict builds, parity work, and full-data backup or
restore on the same device. State and capacity-control roots must be disjoint.

The observational receipt separates:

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

On macOS, valid important-usage capacity can authorize reclaimable space while
immediately-free space must preserve the 64 GiB untouched reserve. An
unavailable or inconsistent optional reading falls back to the conservative
immediately-free gate. Capacity authorizes an attempt; it proves no acquired,
verified, extracted, backed-up, or promoted bytes.

During acquisition, the shared lease is checked while replaying partial hashes,
immediately after each bounded transport read and before those bytes are
written, throughout compressed XML validation, and before and after object
rename and immutable member-receipt publication. Those publication names stay
reversible until the reservation closes durably. A detected reserve, heartbeat,
or close failure is a typed capacity blocker. XML rollback restores its full
validator-bound partial receipt so the exact prefix remains resumable;
non-resumable metadata staging is removed. No object or immutable member
receipt is published. Quarantine rename and receipt publication use the same
pre/post checks and exact rollback. Cleanup failures preserve the original
typed error and add separate typed cleanup evidence. The durable job checkpoint
records the redacted shared-reservation digest, initial
measurement/expiry, peak, and reserve after a successful worker step.

## Durable jobs and operator surfaces

The append-only job ledger accepts only `plan`, `acquire`, and `verify`.
Idempotency, compare-and-set `cancel`/`resume`/`recover`, a cross-process worker
lock, renewable leases, immutable hash-chained events, and phase capacity
checks make work restart-safe. Every acquisition step checkpoints its artifact
index and byte progress. Raw idempotency keys, URLs, paths, headers, validators,
and exception details are not returned.

- Browser: Data Foundation → Wiktionary core-six acquisition.
- API status: `GET /v1/data-foundation/wiktionary-acquisition`.
- API jobs: `GET|POST /v1/data-foundation/wiktionary-acquisition/jobs` plus
  detail and action routes.
- CLI: `hapa-language data wiktionary status|jobs|show|plan|acquire|verify|cancel|resume|recover|worker`.

Browser mutations require the automatic same-origin session, CSRF token, and
idempotency header. HTTP submit only acknowledges durable enqueue; the leased
worker owns the long operation.

The ordinary status projection is deliberately cheap and read-only: it checks
canonical receipt structure and current object length without rehashing or
reparsing the 2.16 GB cohort. It therefore reports `receipt_members`,
`relation_receipts`, and `cohort_receipt_present`, while current
`verified_members`, `verified_relations`, and `cohort_sealed` remain zero or
false. The final `acquire` worker step completes from the deep seal returned by
the canonical verifier rather than from that conservative status projection.
Both successful `acquire` closure and explicit `verify` job results include a
single atomic hash-bound `deep_verification` evidence object: 18 verified members, six
verified relations, the cohort/inventory/relation receipt digests, current-byte
rehash, publisher-metadata revalidation, XML reparse, publication-receipt
revalidation, exact production lock/receipt/vault identity, exact production
counts and bytes, readiness digest/blockers, and an evidence digest. A worker
cannot complete acquire or verify without that whole bundle. On any identity,
count, digest, cross-field, or evidence-hash mismatch the phase fails; defensive
projection also atomically removes every deep claim instead of retaining a
`complete` status, deep truth, 18/6 counts, or custody digests. Receipt presence
alone is never presented as current content integrity.

## Separate extraction dependency

The six dated `*-20260701-siteinfo2-namespacesv2.json.gz` artifacts are a
separate extraction-dependency recommendation, not members 19–24. Their
official job is `namespacesv2`; the six exact compressed objects total 43,052
bytes. This lock records their filenames, lengths, and publisher SHA-1 values
but does not authorize acquisition. A future dedicated lock must compare
namespaces, namespace aliases, magicwords, and general site metadata against
the pinned Wikitextprocessor configuration and fail closed on material drift.
`interwiki` is outside this companion's semantic scope.

## Rights, truth, and current readiness

Wiktionary text requires attribution, contributor-history retention, and
ShareAlike handling. Non-text media is outside this lock. An edition corpus is
not an entry-language corpus; availability is not lexical coverage; missing
source is not lexical absence; cross-edition entries are not equivalence.

Implementation and synthetic/adversarial tests do not claim real custody.
Production readiness remains false because:

- none of the 18 real members has been admitted and sealed by this corrected
  contract;
- the separate siteinfo2 extraction dependency is not locked or acquired;
- template/module closure and full-path decompressor/extractor execution are
  not proven under the production sandbox;
- production-scale extraction and its memory envelope are not proven;
- no production Wiktextract durable worker yet acquires a
  `wiktextract_extraction` shared reservation or feeds its cooperative guard
  into the process-tree supervisor and output stages;
- no current Wiktionary builder/query provider or independent-device backup is
  verified; and
- extraction, promotion, review, and teaching authority remain downstream
  gates.

No fixture is represented as a real download, lexical record, coverage fact,
or runtime receipt.
