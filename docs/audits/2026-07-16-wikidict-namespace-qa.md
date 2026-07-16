# WikiDict legacy namespace-QA audit

Date: 2026-07-16

Board Card: `hlang-wikidict-namespace-quarantine`

Status: verified local engineering evidence

The current QA policy classified the complete 18,882,228-row frozen WikiDict
import and then independently re-derived every fact from the immutable source
rows. The full-source audit finished with zero errors. A separate read-only SQL
cross-check reproduced the anomaly and reciprocal-disagreement totals directly
from exact source bytes rather than trusting the QA projections.

| Measure | Verified result |
| --- | ---: |
| Physical rows | 18,882,228 |
| Classified namespace-zero rows | 0 |
| Namespace facts | 4,886,413 |
| Namespace-quarantined rows | 3,527,405 |
| Known non-main rows | 3,042,554 |
| Unknown ASCII-colon prefixes | 1,188,362 |
| Unknown-namespace rows | 15,354,823 |
| Exact-marker anomaly rows / field facts / occurrences | 740 / 850 / 1,135 |
| Reciprocal disagreement groups / member rows | 309 / 618 |
| Distinct rows quarantined by any QA reason | 3,528,418 |
| Discovery / gap / Card eligible rows | 0 / 0 / 0 |
| Full-source audit errors | 0 |
| QA classification wall time | 1,193.268 s |
| Full-source audit wall time | 618.194 s |

The 309 reciprocal disagreement groups break down as 212 English–Italian, 74
Italian–Japanese, and 23 Italian–Chinese groups. The independent raw-row join
reproduced those exact totals. The independently counted anomaly plane contains
330 source-field facts with 492 occurrences and 520 target-field facts with 643
occurrences. Its canonical result digest is
`38f7013b5603084b269b67d9659a515be383c3e0d55a9ef6df8712a4bb871697`.

The immutable QA facts digest is
`ff774504fa0a08d8542b3e62bb785f0c112125e2770871f16333d69184916a8d`.
The exact terminal receipt SHA-256 is
`f190ca81900e63a705aed3502bb0470aed56ad072116b251381b75c1547dcb94`.
The adjacent
[machine-readable audit](2026-07-16-wikidict-namespace-qa.json) binds these
results to the import, policy, prefix registry, and zero protected-output
deltas.

## Truth boundary

Legacy WikiDict rows do not retain numeric namespace. An unprefixed title is
therefore `unknown_namespace`, never inferred namespace zero. The exact
language-scoped prefix classifier can identify known non-main or unknown-prefix
debt, but it cannot establish main-namespace authority. Literal `@@@u0026`
markers and reciprocal disagreements remain immutable orthogonal facts with no
auto-repair. Every legacy row remains ineligible for expression discovery,
lexical-gap inference, and Card creation until current numeric namespace plus
independent lexical-sense and usage evidence exist.
