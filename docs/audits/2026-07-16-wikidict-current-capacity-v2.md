# WikiDict macOS-aware capacity supersession audit

Date: 2026-07-16  
Board Card: `hlang-macos-capacity-accounting`  
Implementation: `bf31889`

## Result

The live v2 preflight passed conservatively. The selected volume reported
256,273,227,776 immediately free bytes against a 188,978,561,024-byte start
gate, leaving a 67,294,666,752-byte margin while retaining the full
68,719,476,736-byte (64 GiB) untouched reserve.

The optional macOS Foundation important-usage measurement was unavailable, so
the gate credited no purgeable or estimated reclaimable bytes. It passed using
the stricter immediately-free basis. All ten locked capacity, memory, CPU, RSS,
manifest, write-probe, reserve, and budget-arithmetic checks passed.

## Expiry and claim limit

The underlying append-only private receipt was measured at
`2026-07-16T21:24:07.998Z`, expired five minutes later, and is bound here by
SHA-256 without disclosing its private path. Expiry is expected: acquisition,
transform, indexing, backup, and activation must each obtain a fresh same-volume
observation. This dated pass supersedes the earlier storage-blocker reason; it
does not prove download, import, backup, activation, freshness, or a complete
current snapshot.

The machine-readable audit is
[`2026-07-16-wikidict-current-capacity-v2.json`](2026-07-16-wikidict-current-capacity-v2.json).
