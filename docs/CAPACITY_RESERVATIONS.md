# Device-scoped capacity reservations

Status: implemented for current WikiDict acquisition/build, exact-lock
Wiktionary acquisition, legacy query production parity, and full-data v3
backup/restore.

Large local operations coordinate through
`hapa_language.capacity_reservations`. The coordinator does not partition the
Mac, impose an application quota, or treat macOS Storage's reclaimable number
as immediately allocated bytes. It serializes admission on the target
filesystem device so two independent workers cannot both spend the same free
space promise.

Every production caller uses the same owner-private control root,
`~/.hapa-language-capacity-control`, outside replaceable application state and
mutable output trees. `HAPA_LANGUAGE_CAPACITY_CONTROL_ROOT` supplies one
deployment-wide override; Python entry points also accept an explicit override
for isolated tests. A different output or restore target never selects a
different ledger. Read-only status does not create an absent control root.

## Capacity receipt

Every admitted request is bound to:

- operation ID and closed operation type;
- estimated operation peak and untouched reserve;
- filesystem device identity;
- PID, exact process-start marker, and boot marker;
- lease duration, measured time, and expiry;
- idempotency key;
- `volume_total_bytes`, `immediately_free_bytes`,
  `important_usage_available_bytes`, `estimated_reclaimable_bytes`,
  `build_peak_bytes`, `untouched_reserve_bytes`, and
  `reserve_guard_bytes`.

On macOS, important-usage capacity may include purgeable/reclaimable storage.
Admission can use it for the peak estimate only while immediately free space
still preserves the complete untouched reserve. The aggregate admission test
is:

```
sum(active operation peaks) + requested peak + max(active/requested reserve)
    + guard(max(active/requested reserve))
    <= available-for-important-usage
```

and independently:

```
immediately free >= max(active/requested reserve)
    + guard(max(active/requested reserve))
```

The reserve is one shared untouched floor, not multiplied once per worker.
When the optional important-usage measurement is present,
`estimated_reclaimable_bytes` is closed arithmetic, exactly
`max(important_usage_available_bytes - immediately_free_bytes, 0)`; it is not
an independent estimate that a caller may enlarge. Inconsistent measurements
or admission receipts fail closed.

## Append-only custody and recovery

Each device has an owner-private `0700` directory, `0600` interprocess lock,
and `0600` canonical-JSON-lines ledger. Events are sequence-numbered and
SHA-256 hash chained. Event-specific fields are closed. A torn line, changed
hash, missing lock beside a ledger, unsafe permission, hard link, symbolic
link, unknown transition, or invalid arithmetic fails closed; the coordinator
never rewrites committed events. Every candidate transition is semantically
projected before publication. Before appending, a durable owner-private intent
binds the exact prior byte length and digest, prior event hash, device, and
complete candidate event. If append and immediate rollback both fail, a later
locked read may truncate only a suffix that is an exact prefix of that recorded
candidate, or finish an exact complete candidate durably. Any other suffix or
prefix mismatch remains tamper. Each intent uses the candidate event digest as
an immutable unique address and is retained as append-only recovery history;
new appends therefore never require conditional retirement of an old name.
No canonical intent or random publication-stage alias is deleted after a
separate identity check. A locked reader accepts either a private single-link
record or exactly one same-parent, same-inode, mode-`0600`, owner-held random
stage alias with canonical bytes. Extra, mismatched, replaced, or noncanonical
aliases remain tamper and are preserved. This makes status and release retry
deterministic without treating arbitrary torn bytes as valid truth or exposing
a final stat-to-unlink replacement race.

Admissions are atomic under `flock`. A five-second heartbeat remeasures the
immediate reserve. It stops at a pre-reserve guard equal to one-eighth of the
hard reserve, capped at 8 GiB; production work with a 64 GiB reserve therefore
aborts when immediately free space reaches 72 GiB. Lease-renewal events are
bounded to at most one every 30 seconds. A later admission recovers a holder
only when its lease expired, its process ended, its exact process-start marker
shows PID reuse, or its boot marker proves a reboot. Renewal and normal release
are explicit events. Closing a handle performs one final forced capacity and
liveness check. A heartbeat or reserve failure is returned to the caller and
recorded with a typed release reason; an already expired handle is recovered,
not falsely recorded as a normal release.

Close first stops the heartbeat and waits for it to terminate. It never
reports success or appends a release while that thread can still renew or
report a reserve breach. A bounded join failure leaves the handle and ledger
active for explicit retry. A failed release append likewise does not mark the
handle closed: retry re-reads ledger truth and either completes the release or
observes an already-durable release after a torn caller response. If operation
failure is followed by close/rollback failure, the raised error retains the
original typed code and separate typed cleanup evidence.

Denied admissions are also append-only evidence. They are not silently queued:
the queue contract is `fail_closed_no_implicit_queue_explicit_retry_required`.
The redacted projection reports live, recoverable, and queued counts plus a
bounded recent-denial reason list. An operator or durable job manager must
explicitly retry after capacity changes.

## Operation-owned overrun guards

Reservation is an admission promise, not permission to trust a stale estimate.

- Current WikiDict build measures its staging tree and writable process file
  descriptors on the stage device. This includes unlinked SQLite temporary
  files without attributing unrelated allocations from other processes. It
  fails before its operation-owned stage or allocated blocks exceed the locked
  peak, and separately fails before the immediate reserve is crossed.
- Query parity treats caller peaks only as floors. The historical default
  derives three source-database copies plus 1 GiB, covering SQLite's primary
  index, `VACUUM` transient copy, and restored-provider copy. The explicitly
  selected `bulk-load-indexes-v1` strategy derives two copies plus 1 GiB,
  bulk-loads tables, builds the six canonical indexes sequentially, and never
  creates a full-database `VACUUM` copy. A SQLite progress callback measures
  visible workspace blocks and new writable process descriptors—including
  each unlinked sorter or `VACUUM` temporary—and the restore byte copy checks
  after every bounded chunk. The two-copy value is only a source-database-size
  proxy; it does not bound query-index expansion, the largest index sorter, or
  the restored copy. Strategy-specific estimates remain floors, callers may
  only raise them, and the operation-owned overrun guard is authoritative.
- Full-data v3 backup reserves its logical byte-copy worst case even when an
  APFS clone is eligible, so a clone fallback cannot escape aggregate
  admission. Backup byte copies, large hashes, and every SQLite online backup
  invoke the lease guard at bounded progress intervals. V3 restore separately
  reserves the complete staged member closure on the target device while an
  existing target remains allocated, checks every bounded copy chunk, and
  installs only after a forced final guard. Legacy v2 restore is typed
  compatibility debt rather than an uncoordinated write path.
- Exact-lock Wiktionary acquisition reserves the full compressed-custody,
  quarantine, and bounded-I/O peak for every durable worker step. Existing
  partial replay, transport reads, writes, compressed XML validation, object
  publication, and member-receipt publication all pass through a cooperative
  lease callback. A detected capacity failure preserves only a validator-bound
  resumable XML partial and cannot publish a verified object or member receipt.

Network acquisition checks again immediately after every bounded transport
read and before writing those bytes. Object rename, immutable receipt
publication, quarantine rename, and quarantine receipt publication each have
forced checks on both sides of the filesystem mutation. Successful objects,
receipts, snapshots, backups, restores, and parity receipts remain reversible
until the reservation close is durable. Restore is intentionally retention-
biased: late close, stage, install, audit, or rollback failure restores the
verified old target when one exists, but never unlinks its append-only journal
or recursively deletes a stage, failed installation, or quarantine by name.
Those artifacts remain as typed manual cleanup evidence. Other protocols retain
their own strict cleanup contracts, and any failed rollback reports the original
error together with typed cleanup evidence.

Restore replacement has two stricter rules across every state. First, every
same-parent directory transition uses macOS `renameatx_np(RENAME_EXCL)` through
one pinned parent descriptor. A destination that appears before the syscall,
including an empty directory that ordinary POSIX rename could replace, remains
untouched and produces a route-specific conflict. An unavailable primitive or
unsupported filesystem fails closed; there is no check-then-rename fallback.
The source identity is checked immediately before and after the move, without
claiming an atomic compare-by-inode operation that the platform does not offer.

Second, recovery artifacts are retained as manual cleanup debt rather than
unlinked or recursively deleted after a separate identity check. Returned tree
and journal evidence includes the expected device/inode, target semantics,
`automatic_cleanup=false`, and an explicit retry rule. `path` is actionable only
while the canonical name still has that identity. If the name is missing or
replaced, `path` is `null`, the canonical path and observed replacement identity
are reported separately, and custody is
`name_detached_or_replaced_location_unknown`. Stable-rechecked apparent and
allocated bytes are returned when the expected tree can still be measured;
otherwise byte fields are `null` with a measurement error. A displaced old
target was already present in admission accounting; a retained stage or failed
new installation is part of the newly materialized closure that was the
reserved increment. Retention therefore adds no hidden peak claim, but it
remains visible cleanup debt. Restore-debt schema v3 makes that retry boundary
machine-readable: committed verification-only states allow idempotent recheck
only while their final target identity remains bound; a replacement returns a
typed no-action manual-reconciliation receipt. Closed failure states likewise
deny retry until manual reconciliation. Legacy v1 and v2 journals keep their
original validation semantics. This distinction does not authorize automatic
deletion of any retained tree or journal.

The control root must be mutually disjoint from immutable sources, application
state, mutable output, external databases, catalogs/registries, acquisition
receipts, seal authorities, private annotation roots, backup destinations,
backup bundles selected for restore, and restore targets. Every configured
input and output is canonicalized and checked in both containment directions
before a coordinator creates its ledger, so cleanup, replacement, or restore
can never erase the capacity authority or source evidence it depends on.

Acquisition and extraction implementations can use the generic
`reserve_capacity(...)` hook. Current WikiDict and Wiktionary paths use the
shared coordinator directly. No production Wiktextract extraction worker
exists yet, so no extraction reservation is claimed. Its future durable worker
is blocked until it acquires `wiktextract_extraction` for the locked production
peak, feeds cooperative checks into the process supervisor and every output
stage, cleans partial output on failure, and stores a digest-bound reservation
summary. A hook does not grant network, source, rights, activation, or teaching
authority.

## Surfaces

All status surfaces redact paths, filesystem device numbers, PIDs,
process-start/boot markers, and raw idempotency keys:

```bash
python3 -m hapa_language data capacity status
```

```text
GET /v1/data-foundation/capacity-reservations
```

The Data Foundation UI shows live/recoverable/queued counts, aggregate reserved
peak, queue policy, and the latest denial reason. Status reads do not create a
ledger or lock.

## Scope boundary

The coordinator does not make SQLite the serving engine for every workload.
SQLite remains canonical local corpus custody. Elasticsearch and Redis remain
disposable search/cache projections, and reviewed Card actions/lineage belong
in Overwind Postgres. Capacity leases coordinate filesystem allocation across
those jobs; they do not transfer canonical authority.
