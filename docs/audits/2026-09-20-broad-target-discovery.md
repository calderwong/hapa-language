# Broad target discovery — 2026-09-20 Pacific

Status: real-data candidate index and full bulk CSV export completed.

## Outcome

The first broad pass indexed 3,370,332 distinct language/headword records from
3,614,553 retained lexical entries, after scanning all 10,913,996 source rows.
It found **8,105,178 unique unordered cross-language pairs** across 4,482
source language labels and 403,944 language-label pairs. The index contains
5,080 language labels overall, including historical and constructed labels.
These counts are not modern-language coverage or reviewed false-friend counts.
There are 35,152 pairs entirely within the original English/Italian/Japanese/
Chinese/Vietnamese/Korean cohort, including 7,306 English/Italian pairs.

Overlapping match channels:

| Signal | Pairs |
| --- | ---: |
| NFC/case-folded spelling | 1,558,128 |
| Accent-folded spelling (includes many spelling matches) | 2,358,554 |
| Normalized IPA equality | 374,293 |
| One-codepoint IPA neighbors | 5,687,168 |

Semantic triage: 7,049,090 low-gloss-overlap leads; 616,334 unresolved-overlap
pairs; 439,754 pairs with shared-gloss evidence. **None is independently
confirmed by this run.** Low English token overlap is not semantic divergence.
All exact/folded groups were considered; zero near-signature groups exceeded
the 128-original bound. No top-N language cutoff was applied.

## Source receipt

- Upstream: <https://kaikki.org/dictionary/rawdata.html>
- Download: <https://kaikki.org/dictionary/raw-wiktextract-data.jsonl.gz>
- Page-reported dump: 2026-09-02; extraction: 2026-09-16.
- Compressed bytes: 2,900,609,279.
- SHA-256: `c7f0ebb9bc6f7ed8bd396dd338d62ef67e1141fe2acfedb2ef6e09e34fe3d4f9`.
- Attribution/rights: Wiktionary contributors, Tatu Ylonen / Kaikki / Wiktextract;
  definition derivatives CC BY-SA 4.0. Original entry/source-row references
  retained. No paid models, media bytes, quotations or private learner data.
- Retained source and outputs: `STATE_ROOT/discovery/kaikki-20260920/`.
- Source gzip is retained; JSONL was streamed, not expanded to a second large file.

## Coverage gaps worth acting on

| Source language label | Headwords | With usable IPA |
| --- | ---: | ---: |
| English | 607,490 | 68,282 |
| Italian | 136,120 | 46,068 |
| Japanese | 64,336 | 45,077 |
| Chinese | 139,533 | 472 |
| Vietnamese | 30,926 | 4,756 |
| Korean | 29,699 | 23,120 |

These are eligible headwords in this extract, not total vocabulary sizes.
Chinese and Vietnamese pronunciation coverage need attention. Source IPA
conventions also differ: retaining narrow diacritics makes cross-convention
near matching conservative. Add a separately labeled phonetic-feature or
broad-transcription lane next, preserving tone/length/variety and the original
IPA, rather than silently treating the current metric as acoustic distance.
Inflection-only, alternative-form-only and single-character entries are out
of scope for this run and may contain further useful targets.

## Verification

- 29 focused tests passed: target normalization/ingestion/matching/triage/export/
  filters, pilot regression, web authentication, route/CLI parity, node manifest,
  and closed documentation registry.
- The adapter inventory now includes the previous pilot route plus discovery:
  80 advertised API/CLI routes and 84 CLI leaf commands. The older manifest
  still had 78/82; this pass repaired that drift rather than suppressing tests.
- Live browser: 8,105,178-pair summary, English/German `gift`, original senses
  and IPA, Italian/Japanese near-IPA search, and pagination 1–30 → 31–33.
  Browser error log was empty during the checked flows.
- All 8,105,178 rows exported to `targets.csv.gz` (620,358,345 bytes).
  Definitions are previewed in CSV; full retained senses stay in SQLite/API.
- Second Brain registration acknowledged handle
  `hapa-language-broad-targets-2026-09-20`; an exact-row read-only attribution
  lookup verified it. The broader profile command was not run because it would
  read unrelated private profile records. Full Wiki-content indexing is not
  claimed by this narrow lineage writeback.
- `Gift/gift` preserves German poison and obsolete gift senses; its overlap
  signal remains unresolved, demonstrating why the default shows every signal.
- Synthetic fixtures prove mechanics only, not linguistic accuracy. No blinded
  precision estimate or teaching/pedagogy result is claimed.

## Boundaries and operations

Preflight reported `strict_free_bytes=572456398848` and
`macos_available_bytes=2968356521895`; no disk deletion or forced purge.
Spawn graph: one bounded curl acquisition, then one offline Python process per
import/mine/finalize stage, no child workers or model calls. App acceptance tests
use temporary state/owned loopback listeners. The existing task-owned demo
server was restarted through its exact managed lifecycle; the real learner
state was not replaced. The demo remains available for human review.

The source is a separate discovery projection. Existing corpus source-lock,
device-capacity and vocabulary-replacement repairs remain open. Lead IDs are
stable research identifiers, not forged Card IDs or acknowledged public feeds.
See [methods and rerun instructions](../BROAD_TARGET_DISCOVERY.md).
