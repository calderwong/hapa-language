# Independent retained corpus session verification

Recorded: 2026-07-16T23:52:58.531Z  
Status: passed temporal in-place verification; no restore or activation

An independent read-only process revalidated the retained real compaction
session over 26 minutes 33.927 seconds. It recomputed the sealed stage receipt,
both full-file SHA-256 values, SQLite integrity and foreign-key checks, all 22
bounded content-table fingerprints across 23,769,868 rows, the surviving-index
query probe, schema versions, modes, links, and session custody. Every value
matched the original stage receipt.

| Artifact | Logical bytes | POSIX allocated bytes | Schema | SHA-256 | Full SQLite report |
| --- | ---: | ---: | ---: | --- | --- |
| Retained rollback | 49,051,172,864 | 49,056,579,584 | v4 | `65a8a1e4ed925a966d2256f1a55824b107c2176adf9a0f98383f2133e1648de0` | exact match |
| Retained candidate | 44,611,334,144 | 44,622,426,112 | v5 | `e779014b373797621097c6c5746b7cfdb860278744da71cc77098d54a25c8e80` | exact match |

Both artifacts returned integrity `ok`, zero foreign-key violations, content
SHA-256 `acdaf278381a4aae51097eba9a668292d81e0731f366f8f587a4d3b308b9f865`,
and query SHA-256
`5e0ab5014a85032f174e0c8d94a34635e37cb990446faa65561f5388ea01f9c1`.
The rollback retained the redundant v4 index; the candidate omitted it while
retaining and using the accepted unique index. No WAL, SHM, or rollback journal
remained, and artifact plus session identities were unchanged at the observed
boundaries.

## Timing

- rollback SHA-256: 24.151957 seconds; SQLite report: 800.144072 seconds;
- candidate SHA-256: 22.032842 seconds; SQLite report: 747.594663 seconds;
- total measured process duration: 1,593.927259 seconds.

The rendered start and completion timestamps have millisecond precision; the
duration measurement retained microsecond precision and is not asserted as
their arithmetic difference.

## Truth boundary

This is independent temporal verification of the retained files in place. The
process used the pre-existing trusted read-only primitives because it began
before the new public session-verifier API was added. It held no cooperative
application lease and cannot exclude a hypothetical non-cooperative same-owner
writer beyond the unchanged identities, timestamps, hashes, reports, and
closed session layout it observed.

The process made no copy, write, cleanup, or activation attempt and did not
access the canonical production source path. Consequently this audit does not
prove an isolated restore, deterministic rebuild, full-data backup restore,
current activation state, post-swap behavior, or independent-device recovery.
The private session locator is intentionally not published.
