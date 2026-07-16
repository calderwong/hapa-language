# WikiDict legacy real-import audit

Date: 2026-07-16
Board Card: `hlang-wikidict-parser`
Status: verified local engineering evidence

The lossless importer committed the complete pinned legacy WikiDict closure and
then passed its independent full-corpus audit. The run retained all
18,882,228 physical source rows from 27 data blobs and closed custody over 37
inventory entries, including README and CC0 license evidence. It wrote no
titles, directed edges, coverage projections, opportunities, or Card inputs.

| Measure | Verified result |
| --- | ---: |
| Source bytes | 579,179,529 |
| Physical source rows | 18,882,228 |
| Pair blobs / rows | 20 / 7,602,720 |
| Wordlist blobs / rows | 7 / 11,279,508 |
| Duplicate extras | 44 |
| Source conflicts | 0 |
| Literal `@@@u0026` anomaly rows | 740 |
| Semantic quarantine rows | 740 |
| Full audit errors | 0 |
| Import wall time | 7,571.046 s |
| Full audit wall time | 878.228 s |

The content import digest is
`0b44cdcd241e16bc049787fe23de58a431b74e41726903d53b8d2251867b2930`.
The custody-specific import receipt SHA-256 is
`9542a9dded1bae35e1f3d461ba1624543fc7474c4f6d67607178f73b8cb9fa2a`.
The exact acquisition and dataset identities are retained in the adjacent
[machine-readable audit](2026-07-16-wikidict-legacy-import.json).
An idempotent replay against the sealed local state returned the identical
import-run ID, content digest, and complete totals in 2.619 seconds without
adding rows.

The integrated parser, corpus, namespace-QA, opportunity-taxonomy, and data
contract suite also passed 87 tests in 30.353 seconds with Python resource leaks
treated as failures. Fixture tests cover deterministic fresh-state reimport,
idempotent retry, crash rollback, malformed and oversized rows, exact duplicate
and source-conflict classification, raw byte reconstruction, and custody tamper.

## Truth boundary

This audit proves local parser mechanics, immutable row custody, receipt
closure, and source-byte reconstruction. Legacy WikiDict rows still have unknown
numeric namespace. A row remains an interwiki title-alignment observation, not
lexical equivalence or evidence that an expression is absent. The namespace QA,
sense evidence, usage evidence, bilingual review, and Card governance gates are
separate and non-promoting by default.
