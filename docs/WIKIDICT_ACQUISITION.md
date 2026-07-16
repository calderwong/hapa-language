# WikiDict acquisition and offline custody

Status: implemented bounded acquisition foundation  
Reviewed: 2026-07-15  
Board Card: `hlang-wikidict-fetch-verify`

`hapa_language.wikidict_acquisition` is the only source-acquisition boundary
for the pinned WikiDict baseline. It accepts repository identities from the
validated source catalog, never a caller URL, branch, tag, refspec,
destination, archive mode, or extraction option. The catalog plan contains 37
logical objects: 27 data blobs, five README blobs, and five LICENSE references.
The shared CC0 LICENSE blob is grouped by digest, leaving 33 unique Git blobs.
Every logical path is repository-prefixed so five different `LICENSE` paths do
not collide.

## Managed acquisition

The managed network path derives the five HTTPS repository URLs and exact
40-character commit IDs from the closed catalog. Git is non-interactive, only
HTTPS is enabled for the fetch, redirects and local/SSH/Git/HTTP transports are
disabled, and the fetched commit must resolve to the catalog's exact tree ID.
The executable is the fixed owner-controlled `/usr/bin/git`, its environment
uses a fixed system `PATH`, global and system configuration are disabled, and
unsafe local configuration capabilities (includes, URL rewriting, credentials,
proxies, alternate upload programs, hooks, and external object stores) fail
closed.
A dry run reports the immutable plan and performs no source-cache or job write.
Constructing the manager is a separate lifecycle step that creates/opens the
empty owner-only acquisition and artifact-vault roots; `writes_performed` in a
dry-run result refers to the plan operation after that initialization. The
test fingerprints the initialized state tree before and after the dry run.
The release verification in this repository uses bounded local Git fixtures;
it does not claim that the historical multi-gigabyte corpus was downloaded in
the test run.

A contained local fixture is configured by a root, not supplied per request.
Its fixed `wikidict-fixture.json` contract binds repository commit/tree IDs,
Git paths, roles, Git blob IDs, expected bytes, and expected SHA-256 values.
The corresponding repositories live at fixed derived paths. Symlinked or
non-directory repositories, hardlinked manifests/staging files, traversal,
FIFOs, device files, and archives are rejected. No archive is decompressed, so
archive traversal and decompression-bomb input have no accepted execution
path.

Official Wikimedia relational dump identities come only from the verified ADR
0009 decision lock. Callers select a project and `page`, `page_props`, or
`redirect`; they cannot supply a date, URL, byte count, or checksum. The lock
pins all 18 records to `20260701` and verifies its canonical inventory digest
before returning an exact record. `/latest/` and unselected `langlinks` are
unavailable. Dumpstatus SHA-1 and byte length remain upstream custody facts; a
locally observed SHA-256 must still be sealed during a later current-snapshot
acquisition. This Card does not perform a real dump download.

## Two-pass closure and receipts

Each unique Git blob is streamed with a configured per-object and total byte
ceiling into owner-only acquisition staging. Pass one checks exact byte length,
Git-object SHA-1 over `blob <length>\0<bytes>`, and SHA-256. Pass two reopens the
single-link regular staging file and independently checks the expected and
observed SHA-256 and bytes. Duplicate blob identities are resolved in every
repository that claims them; all logical rows for one Git object must agree on
expected SHA-256 and bytes before any staging begins.

The artifact vault is not called until the complete commit/tree/object,
README, LICENSE, and data closure passes. Rejection therefore cannot publish a
partially *verified* snapshot. Each per-object vault record is nevertheless
marked `candidate_closure`; only the terminal acquisition receipt is authority
that the full requested closure completed. Vault publication consumes the
already-open verified staging descriptor, preserves its caller offset, and
enforces SHA-256 and bytes inside vault staging before content or metadata can
become visible. A terminal snapshot is deterministic and excludes
wall-clock time and job identity; the acquisition receipt separately records
start/acquisition time, expected and observed SHA-256/bytes, quarantine errors,
and the deterministic snapshot. Completed-object receipts and stage files make
an interrupted run resumable. An unreceipted partial file from a process crash
is deleted and streamed again from byte zero; a damaged receipted object is a
terminal integrity failure. A verified retry checks the vault, removes stale
staging remnants, and returns the original receipt. Terminal quarantine
receipts are immutable and are restored if their mirror file is absent.
If the Nth vault member fails, earlier members remain truthful candidates, the
job is quarantined with no terminal snapshot, and offline verification cannot
mistake that partial publication for a completed closure.

`verify_offline(job_id)` uses no network. It rechecks the exact receipt and
snapshot schemas, source/scope/language identity, constant truth boundary,
catalog plan or fixture-manifest digest and logical inventory, deterministic
snapshot digest, 37-logical/33-unique counts for the pinned catalog, five
README plus five LICENSE bindings, expected/observed SHA-256 and byte counts,
every Git-object SHA-1, content groups, and each candidate vault metadata
source-path/snapshot binding. Missing, semantically rewritten, or tampered bytes report
`quarantined`; they are never silently reacquired or called available.
Both top-level contracts are closed: even an unknown field accompanied by
self-consistently recomputed unkeyed digests and vault metadata is rejected.
The parser-facing `verified_receipt(job_id)` holds the acquisition lock,
validates and verifies the initially loaded receipt object without reloading
its path, rejects a replacement before return, and returns a defensive copy of
that exact verified object.
The vault's verified-descriptor API likewise keeps verification and streaming
on the same borrowed descriptor. See
[WikiDict legacy lossless import](WIKIDICT_LEGACY_IMPORT.md).

## Custody boundary and limits

Acquisition jobs, quarantine receipts, source cache, and staging live below
`STATE_ROOT/acquisition`. Verified raw bytes live below the content-addressed
artifact vault. Neither location is the learner/private ledger, public event
ledger, Card-plane spool, packaged ten-Card data, or corpus projection. Tests
place canaries in private, public, and corpus database paths and prove that
acquisition leaves them byte-for-byte unchanged. State, acquisition, jobs,
quarantine, staging, and source directories are pinned by descriptor and
device/inode identity. Every managed operation rejects a missing, renamed,
symlinked, or replacement visible directory; it never follows a replacement
path outside the state root.

Default ceilings are 2 GiB per object, 8 GiB per closure, 256 unique objects,
an 8 GiB free-disk reserve, five-minute Git metadata commands, and a one-hour
Git object stream. Disk preflight accounts for remaining private staging plus
a full vault closure at peak, and the managed Git cache is rescanned against
the total-byte ceiling while each repository fetch runs and again after it
finishes. Before each network fetch, free-space preflight reserves the entire
remaining growth from the current cache size to that ceiling. The managed catalog fetch
has a six-hour process ceiling.
Operators should lower data ceilings for fixtures. Backup v2 excludes both the
acquisition state and artifact vault. Full-data backup v3 must capture and
verify these receipts, catalogs, README/LICENSE evidence, all required bytes,
and the corpus snapshot before any surface says the language foundation is
fully backed up. Acquisition deliberately does not register a CorpusStore
dataset or dataset-file row: the parser/import Card owns that transition and
may perform it only after this complete verified receipt. The acquisition
receipt makes no corpus-import claim.

## Verification

```sh
python3 -W error::ResourceWarning -m unittest tests.test_wikidict_acquisition
```

The suite covers the 37/33 catalog closure, repository-prefixed paths,
duplicate-license grouping, immutable dated-dump identity, dry run, two-pass
hashing, resume, repeat idempotency, offline verification, deterministic
snapshot identity, ledger isolation, checksum/tree/partial/tamper failures,
duplicate-custody conflict, crash restart, descriptor-to-vault publication,
exact semantic-closure tampering, state-directory replacement, traversal,
symlink, hardlink, FIFO, mutation race, archive-shaped input, oversize input,
and an SSRF-shaped fixture-root rejection.
