# Real corpus v5 compaction staging audit

Recorded: 2026-07-16T23:12:20.008Z  
Status: verified staging only; activation not executed

The historical 49,051,172,864-byte schema-v4 corpus was copied through the
guarded immutable path into a private staging session. The canonical source
path, bytes, inode/generation custody, and zero-byte WAL remained unchanged.
The retained rollback and a separate schema-v5 candidate are bound by sealed
SHA-256 receipts; no swap, activation, or production write occurred.

| Artifact | Logical bytes | SHA-256 |
| --- | ---: | --- |
| Canonical source | 49,051,172,864 | `f457fe6cea6276b040b3e4a20c61924cd575869ad736f4e1859e5e317d4928c3` |
| Retained rollback | 49,051,172,864 | `65a8a1e4ed925a966d2256f1a55824b107c2176adf9a0f98383f2133e1648de0` |
| Unactivated v5 candidate | 44,611,334,144 | `e779014b373797621097c6c5746b7cfdb860278744da71cc77098d54a25c8e80` |

The candidate is 4,439,838,720 logical bytes (9.05%) smaller than the source.
That is a prospective file-length reduction only. Production bytes have not
been reclaimed, allocated blocks were not used as APFS ownership evidence, and
unique extent bytes remain unknown.

## Capacity and custody

The new five-minute capacity receipt measured 255,772,135,424 immediately free
bytes. The immutable three-snapshot peak plus the untouched 64 GiB reserve
required 215,872,995,328 bytes, leaving 39,899,140,096 bytes at the start gate.
All four live phase checks passed before rollback, staged copy, candidate
vacuum, and final source re-probe. Optional important-usage and reclaimable
capacity remained unknown; the run used the conservative immediately-free
basis.

The workflow compared the main file identity and SHA-256, SQLite generation,
page and schema state, hashed WAL, rollback-journal absence, and a second full
source snapshot. The stable SHM was treated only as transient lock state. The
source and final probe both remained schema v4 with 23,769,868 content rows.

## Verification

- rollback, migrated stage, candidate, and final source probe share content
  SHA-256 `acdaf278381a4aae51097eba9a668292d81e0731f366f8f587a4d3b308b9f865`;
- the bounded namespace query result is identical at SHA-256
  `5e0ab5014a85032f174e0c8d94a34635e37cb990446faa65561f5388ea01f9c1`;
- integrity checks are `ok`, foreign-key violations are zero, and the surviving
  unique namespace index is present;
- the candidate is schema v5, the duplicate namespace index is absent, and the
  retained rollback remains schema v4;
- both retained files are mode `0600`, single-link, SHA-256-bound, and fsynced.

Private receipt SHA-256:
`91427405d543186dced6002f4cbbb82a97af5894ee486d431e579bac2edba78f`.
The private session locator is intentionally not published.

## Remaining operator gate

Activation remains `operator_required_not_executed`. A later operator window
must quiesce every reader and writer, obtain a fresh capacity receipt, complete
a non-busy TRUNCATE checkpoint, close the connection, require canonical WAL,
SHM, and rollback-journal sidecars to be absent, reproduce the sealed rollback
logical report, verify both retained artifact hashes and modes, perform the
same-filesystem atomic replacement, fsync the parent, reopen through
`CorpusStore`, and repeat integrity, foreign-key, schema, content, and query
verification. The rollback remains retained until that post-activation review
is explicitly accepted.

This audit does not prove a current WikiDict snapshot, independent-device
backup, production search/cache routing, reviewed Card delivery, or release
readiness.
