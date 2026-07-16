# WikiDict current-refresh capacity audit

Date: 2026-07-16  
Board Card: `hlang-wikidict-current-refresh-builder`  
Decision: `wikidict-refresh-20260701-page-pageprops-redirect-v1`

## Result

The live production preflight is **capacity blocked**. The selected state
volume had 162,430,926,848 bytes free; the accepted start gate is
188,978,561,024 bytes (176 GiB), leaving a 26,547,634,176-byte shortfall.

The preflight measured the selected volume and host at runtime. Its owner-only
write probe passed, physical memory and RSS checks passed, and the closed
18-artifact manifest remains within its compressed-artifact ceiling. Free
space is the only failed gate. This measurement does not authorize weakening
the gate.

## Acquisition truth

The closed dated plan covers `page`, `page_props`, and `redirect` for English,
Italian, Japanese, Chinese, Vietnamese, and Korean: 18 SQL artifacts plus six
exact `dumpstatus.json` records. At audit time all 24 records were missing, no
partial existed, no production bytes had been downloaded, and no network
request was attempted by the audit.

Accordingly, there is no production current snapshot, no active pointer, no
current-coverage claim, and no backup or restore claim for the current route.
The pinned legacy six-language snapshot remains the complete local evidence
foundation described by the separate legacy and slice-seal audits.

The machine-readable receipt is
[`2026-07-16-wikidict-current-capacity.json`](2026-07-16-wikidict-current-capacity.json).

## Safe next action

Free or attach at least 26,547,634,176 additional bytes on the selected state
volume, then rerun the live preflight. Acquisition must still be explicit and
must verify all six dated dump-status documents before any SQL artifact is
eligible.
