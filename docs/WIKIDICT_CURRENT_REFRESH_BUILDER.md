# WikiDict current-refresh builder

Status: implemented as a staged, non-activating data-foundation component.

Authority: ADR 0009 and
`docs/adr/wikidict-refresh-decision.v1.json`.

Implementation: `hapa_language/wikidict_current_refresh.py`.

Focused verification: `tests/test_wikidict_current_refresh.py`.

Integration boundary: the builder and acquisition owners remain in the Python
application core. The shared HTTP service, CLI, and browser expose both a
separate pure read-only inspection projection and durable plan/fetch/build/
verify jobs. Activation, rollback, and lineage-repair controls remain absent.

## Claim boundary

The builder creates a dated six-Wikipedia **topic-title alignment graph**. A
shared QID is retained as `external_topic_identity_not_lexical_sense`, and every
edge is typed `interwiki_title_alignment`.

It does not assert any of the following:

- translation equivalence;
- a lexical gap;
- untranslatability or inexpressibility;
- suitability for teaching;
- acceptance as a learning Card.

A missing QID or missing edge is `coverage_unknown`. Exact source title bytes
are BLOB identity. A display, Unicode normalization, underscore conversion,
case fold, tokenizer output, or search key cannot replace them.

The component produces only `current_staged` snapshots. It does not change an
active pointer. A snapshot receipt explicitly records that activation, backup,
and restore have not occurred.

## Closed production authority

The loader pins the canonical digest of the complete machine decision lock, not
only a convenient subset. It then independently verifies:

- common snapshot date `20260701`;
- languages `en`, `it`, `ja`, `zh`, `vi`, and `ko`;
- exactly one `page`, `page_props`, and `redirect` artifact per language;
- exactly 18 selected gzip SQL files and `4,333,272,398` compressed bytes;
- manifest digest
  `3594511d6571d268732d5ed69234d8ea83fbb4d5c132927c287d323081af1620`;
- exact HTTPS date/project/filename URLs, with no `latest` route;
- exact official SHA-1 and byte length for each SQL file;
- one exact dated `dumpstatus.json` byte/SHA-256 pin per language;
- the truth, acquisition, activation, and capacity policies.

The lock intentionally keeps every production `local_sha256` null. A local
SHA-256 exists only after the corresponding bytes have been acquired and
verified; it belongs in the immutable acquisition receipt.

`locked_manifest()` is therefore a metadata plan, not download evidence. Its
truth state is `partial` and its claim says that no production artifact bytes
are implied.

## Live capacity gate

Production acquisition and build also hold the renewable device reservation
described in [Device-scoped capacity reservations](CAPACITY_RESERVATIONS.md).
Acquisition now passes that lease into existing-object verification, partial
hash replay, every bounded transport read/write, and forced checks immediately
after a read and before its bytes can be written. Verified-object rename and
immutable-receipt publication are each checked before and after the mutation.
Those names remain exactly reversible until the reservation closes durably. A
detected capacity or close failure therefore leaves a validator-bound resumable
partial, never a half-published object/receipt pair. Quarantine rename and
quarantine-receipt publication use the same checked rollback rule. The
owner-private capacity control root must be mutually disjoint from replaceable
current state. Receipt readers also recognize and preserve one exact
same-parent, same-inode `.receipt-stage-<32 lowercase hex>` hard-link crash
alias only when owner, mode, link count, and canonical bytes all verify. Any
extra or mismatched alias remains tamper.
The builder's runtime disk guard now counts only its managed stage and new
writable process file descriptors on that device, including unlinked SQLite
temporary files. It no longer attributes unrelated same-volume allocations to
this builder.

`capacity_preflight(state_root)` measures the selected state volume and current
host at call time. It does not reuse the workstation measurements frozen in the
ADR or a prior failed receipt as current evidence. Every observation is written
once under
`STATE_ROOT/wikidict-current-refresh/capacity-receipts/capacity-<sha256>.json`;
the application never overwrites an earlier pass or failure.

The v2 receipt separately records:

- `volume_total_bytes`;
- `immediately_free_bytes`, from the filesystem's currently allocatable blocks;
- optional `important_usage_available_bytes`, from macOS Foundation when that
  provider is present and returns a consistent positive value;
- `estimated_reclaimable_bytes`, computed only from that optional measurement;
- `build_peak_bytes`, the 112 GiB allocation ceiling;
- `untouched_reserve_bytes`, the 64 GiB operating reserve;
- `measured_at` and `expires_at`, separated by five minutes.

The optional macOS value is never invented. A missing bridge, unsupported
platform, zero/unavailable result, or value inconsistent with immediately free
space is typed in `important_usage_measurement`, leaves both optional byte
fields null, and falls back to the stricter immediately-free start gate.

The accepted bounds remain unchanged:

| Component | Locked maximum |
| --- | ---: |
| Selected compressed artifacts | 8 GiB |
| Staging, decompression, and temporary work | 24 GiB |
| Final index | 32 GiB |
| Backup bundle and working headroom | 48 GiB |
| Operating reserve | 64 GiB |
| Minimum free bytes before production work | **176 GiB** |
| Process RSS | 8 GiB |
| I/O chunk | 8 MiB |
| Fetch / transform / backup / total time | 6 h / 12 h / 6 h / 24 h |

The 8 + 24 + 32 + 48 GiB allocation ceiling plus the 64 GiB untouched reserve
is the 176 GiB start gate. On macOS, a verified important-usage measurement may
cover the start gate only while immediately free space still preserves the full
64 GiB reserve. When that optional measurement is unavailable, immediately
free space must cover all 176 GiB. A failed report is explicitly typed
`capacity_blocked`. A passing, unexpired report is only
`capacity_ready_for_attempt_only`; it is not fetch, import, backup, restore, or
activation proof. Expired reports remain historical evidence but cannot keep a
current query/status projection blocked or authorize production work. Each
fetch/build phase reruns the live gate. Do not weaken this bound from an
observed low-space result.

Example inspection, which performs no network request:

```python
from pathlib import Path

from hapa_language.wikidict_current_refresh import (
    CurrentDumpAcquirer,
    capacity_preflight,
    locked_manifest,
)

state = Path.home() / "Library" / "Application Support" / "Hapa Language"
manifest = locked_manifest()
capacity = capacity_preflight(state)
acquisition = CurrentDumpAcquirer(state).status()
```

For public status inspection, prefer the projection surface:

```sh
python3 -m hapa_language data current status
```

Its API equivalent is `GET /v1/data-foundation/current-refresh`. Both inspect
only already-present immutable receipts and bytes. They do not call
`capacity_preflight`, construct mutation-owning acquisition/builder/lineage
helpers, create managed paths, recover mirrors, or use the network. The
projection deeply rechecks finalized acquisition objects, reports partial byte
progress, inventories staged snapshot receipts/content addresses/byte sizes,
verifies active and previous lineage registrations, and emits closed gate
reason codes. Staged database hashing remains a dedicated verification action
and is truthfully not claimed by this lightweight status projection. Until it
runs, staged inventory and active-pointer identity cannot satisfy build,
activation, rollback, or production-current-coverage truth. Capacity receipts
are also bound to the measured root and filesystem device; copied receipts are
nonactionable on another target. The CLI dispatches this command without
initializing writable application stores, and the browser exposes a dedicated
current-only refresh action.

## Durable operator jobs

Production phases are exposed through a separate append-only job owner, not
through the pure status projection:

```sh
python3 -m hapa_language data current plan --dry-run
python3 -m hapa_language data current fetch \
  --network-authority allow_exact_wikimedia_https \
  --idempotency-key fetch-20260716-001
python3 -m hapa_language data current jobs
python3 -m hapa_language data current worker --once
```

The API equivalents are the protected current-refresh job collection and its
per-job action route. A submit is appended as `requested` and `queued` before
the adapter acknowledges it. Stable job IDs are derived from idempotency keys;
raw keys are not retained. Every cancel/resume/recover action uses an expected
state and exact version. Dry runs validate those compare-and-set and lease rules
without appending.

One global cross-process worker lock serializes current-refresh phases. A
claimed job records and renews a lease; expired work is append-only
`interrupted`/`recovered`, never silently rewritten. Fetch advances through
the closed 24-member manifest in bounded byte steps, with a durable member
cursor. The capacity preflight runs before every step, including a resumed
step, and fetch requires the explicit exact-Wikimedia authority. Plan, build,
and verify never receive network authority. HTTP requests only enqueue; they do
not own multi-hour work.

The builder remains a monolithic integrity-bound phase. A cancel received
while it is inside `build_current()` is recorded immediately as `cancelling`
and applied at the next safe phase boundary; it does not tear down SQLite in
the middle of a transaction. Verification deeply opens each retained snapshot
with `CurrentSnapshotQuery`. Neither build nor verification activates a
snapshot, changes lineage pointers, claims production coverage, or accepts
teaching content.

## Staged acquisition

`ResumableArtifactVault` owns the low-level mechanism. Each source object is
bound to a closed `AcquisitionSpec` and acquired as follows:

1. take an exclusive per-spec process lock;
2. open a single-link, owner-only partial file without following symlinks;
3. replay SHA-1 and SHA-256 over any existing prefix;
4. request exactly the remaining range;
5. reject a changed final URL, redirect, wrong status, wrong `Content-Range`,
   wrong `Content-Length`, transfer content encoding, over-read, or oversized
   response;
6. preserve a safely interrupted or truncated prefix for a later exact range
   resume;
7. verify exact byte length, official SHA-1, and any pre-pinned SHA-256;
8. compute the local SHA-256 and atomically publish only the verified object at
   its SHA-256 content address;
9. write one immutable receipt binding the source URL, date, byte length,
   official SHA-1, local SHA-256, truth state, and license boundary.

Steps 8 and 9 are one reversible capacity transaction: each publication is
guarded before and after its rename/write and neither becomes successful until
the reservation release is durably recorded. A late check or close failure
restores the verified partial and removes only the receipt created by that
attempt. Staging and quarantine cleanup are strict; if rollback itself fails,
the error preserves the original typed cause plus typed cleanup evidence.

The production HTTPS transport sends identity encoding plus the descriptive
`HapaLanguage/0.1.0 (+https://github.com/calderwong)` User-Agent. This both
keeps byte/range verification stable and identifies the client to Wikimedia;
the generic Python User-Agent is not used.

Checksum, URL, range, encoding, or managed-path failures are quarantined.
Partial objects remain `partial`, are never queryable, and cannot satisfy a
builder closure.

Receipt verification is a closed contract, not acceptance of a self-hashed
JSON claim. It rehashes the object, binds observed SHA-1 to the local bytes,
binds every receipt field to its `AcquisitionSpec`, and, for dumpstatus, requires
`local_sha256` to equal the ADR's exact-byte SHA-256 pin.

`CurrentDumpAcquirer` is the production facade. It selects only records from the
ADR lock. Network use is never implicit: a caller must provide a transport or
set `allow_network=True`. It also runs the live capacity gate. For each
language, exact `dumpstatus.json` bytes must verify first; its three required
jobs must be `done`, and the selected filename, size, and SHA-1 must match the
lock before any SQL file is eligible.

A deliberate production sequence is:

```python
from hapa_language.wikidict_current_refresh import LANGUAGES, TABLES, CurrentDumpAcquirer

acquirer = CurrentDumpAcquirer(state)
report = capacity_preflight(state)
if not report["ok"]:
    raise RuntimeError(report["result"])

for language in LANGUAGES:
    acquirer.acquire_dumpstatus(language, allow_network=True)
    for table in TABLES:
        acquirer.acquire_artifact(language, table, allow_network=True)
```

That code is an operator action, not part of fixture verification. The builder
implementation and its tests do not download the 4.33 GB production closure.

The current snapshot is also **not CC0-relabeled**. Receipts retain the
Wikimedia source and Terms of Use boundary; redistribution requires a separate
rights gate. Synthetic fixture receipts are explicitly marked synthetic and
cannot satisfy production closure.

## Streaming SQL and identity rules

The importer reads gzip and SQL in bounded chunks. It discovers the required
column positions from each dump's bounded `CREATE TABLE` declaration rather
than assuming a historical tuple order. It parses MySQL quoted byte strings and
escapes across arbitrary chunk boundaries, verifies the gzip trailer, and
rehashes the compressed source during import against both acquisition digests.

Rows are first staged in SQLite. Final graph membership is independent of
arrival order:

- a canonical member is namespace 0, non-redirect, and has exactly one valid
  `Q[1-9][0-9]*` `wikibase_item` value;
- duplicate page IDs, duplicate numeric-namespace/exact-title identities,
  malformed QIDs, missing pages, conflicting properties, and same-wiki
  duplicate canonical pages for a QID are quarantined;
- pages without QID are counted as coverage only;
- non-main pages are measured and excluded.

Redirect aliases require a unique namespace-0 redirect source and a unique
same-wiki path to a canonical namespace-0 target. Resolution is bounded at
eight hops. Immediate target title bytes, resolved canonical title bytes, hop
count, fragment, inherited QID, alias page ID/title, and
`alias_kind=wikipedia_redirect` are retained. Broken, cyclic, cross-namespace,
interwiki, conflicting, and over-budget redirects are quarantined without
repair. Wikipedia redirects are never merged with Wikidata entity aliases.

For each QID, the builder emits every ordered pair of observed languages. A QID
present in all six languages yields 30 edges. The immutable receipt contains a
30-key directed-pair count and a separate measured `vi>ko` / `ko>vi` section,
including zeroes when those observations are absent.

## Immutable staged snapshot

`CurrentRefreshBuilder.build_current()` refuses to run until all six exact
dumpstatus receipts, all 18 verified production artifact receipts, and the live
capacity gate pass. `build(..., synthetic_fixture=True)` exists only for the
closed fixture-scale proof.

The builder imports each compressed artifact inside one explicit durable SQLite
transaction; batch inserts never run as row-at-a-time autocommits. SQLite
temporary relations are file-backed with explicit 64 MiB main and temporary
page-cache budgets. This keeps the independent 8 GiB RSS guard meaningful on
the real six-language corpus instead of consuming RAM in proportion to the
derivation. A SQLite progress handler checks the transform deadline, RSS,
managed staging bytes, actual volume allocation delta, and untouched 64 GiB
reserve during long indexes, joins, recursive redirect resolution, integrity
checks, and `VACUUM`. Before import, the builder verifies that SQLite's selected
temporary directory is on the same filesystem as the capacity-gated stage, so
the volume allocation check includes spill files. Parser batches perform the
same checks outside long SQL statements. It then derives deterministic
canonical/alias/edge/coverage/quarantine tables, drops raw staging tables,
verifies SQLite integrity, vacuums out of WAL, and seals:

- a logical semantic digest;
- SQLite application ID, schema version, and schema fingerprint;
- physical database byte length and SHA-256;
- exact source SHA-1 + local SHA-256 + receipt bindings for all 18 artifacts;
- exact dumpstatus bindings for production builds;
- coverage, quarantine, alias, total-edge, 30-pair, and vi–ko counts;
- license and truth boundaries;
- `current_staged`, `activation_performed=false`, `backup_verified=false`, and
  `restore_verified=false`.

The receipt and database are published under the semantic content address. An
existing snapshot is reused only after its immutable receipt and database hash
verify. New snapshot-directory publication is checked on both sides of the
rename and remains reversible until the build reservation closes durably. A
late close failure returns the directory to staging and strictly removes the
stage; it cannot report a successful snapshot. No active snapshot pointer is
read or changed here.

`CurrentSnapshotQuery` rechecks the receipt, full database SHA-256, application
ID, schema version, and schema fingerprint. It also recomputes the semantic
digest from every sorted logical table, verifies the content-addressed path and
snapshot metadata, and rederives total and all 30 pair counts. Existing snapshot
reuse passes through the same verifier. Only then is SQLite kept open with
`mode=ro`, `immutable=1`, and `query_only=ON`. Its output returns exact title
bytes and repeats that lexical equivalence is not claimed. A SQLite authorizer
allows only read/select actions and denies functions, mutation, transaction,
pragma, attach, detach, and schema operations. Query code has no network path.

```python
from hapa_language.wikidict_current_refresh import (
    CurrentRefreshBuilder,
    CurrentSnapshotQuery,
    snapshot_directory,
)

receipt = CurrentRefreshBuilder(state).build_current()
directory = snapshot_directory(state, receipt["semantic_digest"])
with CurrentSnapshotQuery(directory) as query:
    measured = query.alignments("vi", "ko", qid="Q100")
```

## Verification and remaining gates

Run the focused adversarial suite with:

```sh
PYTHONDONTWRITEBYTECODE=1 python3 -m unittest tests.test_wikidict_current_refresh -v
```

It covers whole-lock drift, `latest` drift, low live capacity, truthful empty
production status, forged self-hashed dumpstatus custody, interrupted range
resume, URL/range/encoding/checksum and managed-path attacks, every-byte SQL
chunk boundaries, reordered/missing SQL columns, exact NFC/NFD/underscore
bytes, malformed/conflicting/duplicate QIDs, bounded redirect chains and every
quarantine class, explicit import transactions, bounded file-backed SQLite temp policy,
progress-handler RSS abort, deterministic receipt arrival order, all 30
six-language edges, measured vi–ko directions, semantic/path/count rederivation,
receipt/database tampering, and network-disabled fixture rebuild/query.

The synthetic proof is parser and custody parity only. The pure read-only
UI/API/CLI truth-state projection remains independent from the durable
non-activating operator jobs; the presence of those controls is not production
execution evidence. Full-data v3 now has a fixture-proven exact
current-provider/acquisition closure, repeated restored query oracles, and
activation-proof membership; the real 24-record snapshot must still pass that
backup/restore path. Before any production snapshot can become
`current_active`, separate Cards must also provide and verify production
acquisition and performance evidence, compare-and-swap activation, and
rollback from an established verified legacy pointer.
