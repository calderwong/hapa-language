# Real corpus v5 isolated clone-restore audit

Recorded: 2026-07-17T00:45:18.815Z  
Status: verified same-device isolated restore; activation not executed

The retained 44,611,334,144-byte v5 candidate was restored into a new private
same-device session with the macOS `clonefile(2)` syscall. The implementation
contains no command-line copy or byte-copy fallback. The restored file has a
distinct inode, one link, mode `0600`, and exact SHA-256
`e779014b373797621097c6c5746b7cfdb860278744da71cc77098d54a25c8e80`.
The clone remains retained for explicit review and cleanup.

The 44-minute 51.104-second run first repeated the complete retained rollback
and candidate verification under the cooperative source-session lease. It then
cloned the candidate, recomputed its file digest, and repeated the full SQLite
report over 23,769,868 rows. The restored database is schema v5, returned
integrity `ok`, zero foreign-key violations, content SHA-256
`acdaf278381a4aae51097eba9a668292d81e0731f366f8f587a4d3b308b9f865`,
and query SHA-256
`5e0ab5014a85032f174e0c8d94a34635e37cb990446faa65561f5388ea01f9c1`.
Its database report exactly matched the sealed candidate report at SHA-256
`a558df89d92674eee5791fbfa44d94a6c323805b9beae733d29f22a2cf4434dd`.

## Capacity

| Phase | Immediately free | Required free | Margin |
| --- | ---: | ---: | ---: |
| Before clone | 159,885,037,568 | 68,786,589,696 | 91,098,447,872 |
| After clone | 159,899,414,528 | 68,786,589,696 | 91,112,824,832 |
| After verification | 159,810,727,936 | 68,786,589,696 | 91,024,138,240 |

Each five-minute observation records the approved total/free/important/
reclaimable/peak/reserve/time/expiry fields. Important-usage capacity and
reclaimable bytes remained unknown, so all three gates used conservative
immediately-free accounting. The 64 GiB untouched reserve remained protected.
The near-constant free-space readings are consistent with clone-only behavior;
they are not an APFS unique-extent measurement.

Restore receipt SHA-256:
`b593e6d8466f8e1c836625024beee7038198039f039a580faa88708194d2cba3`.
Receipt file SHA-256:
`7de934998078a6fe239a6734fbd3cf73db7ed36cd7b7a53b45f529f74a9ae4c0`.
The source and restore locators are intentionally not published.

## Truth boundary

This proves a same-device copy-on-write isolated corpus restore, not an
independent byte copy, device-loss backup, or full application-state restore.
The verifier received no production locator, made no production write, and did
not inspect or execute activation. The stage receipt still says
`operator_required_not_executed`. The cooperative lease cannot exclude a
hypothetical non-cooperative same-owner writer between observation boundaries;
the real window was manually quiesced.

This audit also does not prove a current WikiDict snapshot, current lineage,
production search/cache routing, or release readiness.
