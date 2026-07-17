# Real corpus v5 candidate storage accounting

Recorded: 2026-07-17T00:58:52.669Z  
Status: verified read-only candidate page accounting; not activated

The retained 44,611,334,144-byte v5 candidate was opened query-only and its
SQLite object-page map was aggregated with `dbstat`. The 109.013321-second
measurement left its device, inode, length, allocated blocks, mode, link count,
mtime, and ctime unchanged. WAL, SHM, and rollback-journal sidecars were absent
before and after. The private locator is not published.

## Before and after

| Account | Historical v4 | Candidate v5 | Change |
| --- | ---: | ---: | ---: |
| File/page bytes | 49,051,172,864 | 44,611,334,144 | -4,439,838,720 |
| Index objects | 78 | 77 | -1 |
| Index pages | 7,075,981 | 5,992,035 | -1,083,946 |
| Index page bytes | 28,983,218,176 | 24,543,375,360 | -4,439,842,816 |
| Table pages | 4,899,386 | 4,899,386 | 0 |
| Table page bytes | 20,067,885,056 | 20,067,885,056 | 0 |
| Internal page bytes | 65,536 | 69,632 | +4,096 |
| Freelist pages | 0 | 0 | 0 |

The candidate is 9.05% smaller by logical file length. The reduction is wholly
in the index plane: table-page bytes are unchanged, while the index map lost
4,439,842,816 bytes. One additional 4,096-byte internal page reconciles that
index delta to the exact file delta. As in the baseline, `dbstat` accounts for
all pages except SQLite's reserved 4,096-byte lock-byte page.

The candidate has 77 index objects using 24,543,375,360 bytes, with
23,303,675,426 payload bytes and 637,409,489 unused bytes. Its 23 table objects
use 20,067,885,056 bytes. The standard storage receipt validates at SHA-256
`48d291aa35985e8d367422904ee72224ae7db9913fe378d22f5f5e6a7c6fe55d`.

## Truth boundary

This audit completes candidate-side logical, allocated, page, table, and index
accounting. It does not rerun content/query parity, claim APFS unique-extent
ownership, reclaim production bytes, prove independent storage, or activate
the candidate. Those claims remain governed by the separate staging,
independent-verification, and isolated clone-restore audits.
