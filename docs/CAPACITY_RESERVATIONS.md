# Device-scoped capacity reservations

Status: implemented for current WikiDict acquisition/build, legacy query
production parity, and full-data v3 backup/restore.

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

## Append-only custody and recovery

Each device has an owner-private `0700` directory, `0600` interprocess lock,
and `0600` canonical-JSON-lines ledger. Events are sequence-numbered and
SHA-256 hash chained. Event-specific fields are closed. A torn line, changed
hash, missing lock beside a ledger, unsafe permission, hard link, symbolic
link, unknown transition, or invalid arithmetic fails closed; the coordinator
never truncates or rewrites the ledger.

Admissions are atomic under `flock`. A five-second heartbeat remeasures the
immediate reserve. It stops at a pre-reserve guard equal to one-eighth of the
hard reserve, capped at 8 GiB; production work with a 64 GiB reserve therefore
aborts when immediately free space reaches 72 GiB. Lease-renewal events are
bounded to at most one every 30 seconds. A later admission recovers a holder
only when its lease expired, its process ended, its exact process-start marker
shows PID reuse, or its boot marker proves a reboot. Renewal and normal release
are explicit events.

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

Acquisition and extraction implementations can use the generic
`reserve_capacity(...)` hook with operation types such as
`wikidict_acquisition`, `wiktionary_acquisition`, or
`wiktextract_extraction`. A hook does not grant network, source, rights,
activation, or teaching authority.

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
