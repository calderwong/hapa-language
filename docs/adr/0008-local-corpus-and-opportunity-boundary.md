# ADR 0008 — Local corpus and expression-opportunity boundary

Status: accepted

Decision date: 2026-07-15

Board card: `hlang-data-contract`

## Context

Hapa Language 0.1 ships ten small, reviewed-as-candidate Card packages from
`data/`. The next quest adds multi-million-row WikiDict title alignments,
monolingual title lists, later lexical/corpus evidence, discovery projections,
and private curator decisions. Those objects have different scale, licensing,
truth, recovery, and publication requirements from packaged Cards and signed
learner/public history.

WikiDict is CC0 interwiki title reference data derived from Wikipedia/Wikidata.
Its rows do not contain lexical senses, part of speech, definitions, examples,
frequency, or proof of translation equivalence. A missing row can be caused by
source age, namespace handling, redirects, extraction defects, or absent target
coverage. It cannot establish that a language lacks a word or cannot express a
meaning.

## Decision

### Four custody planes

1. `data/` remains immutable packaged custody for the ten curated candidate
   Cards, Claims, meaning graphs, their small source registry, and small source
   catalogs. Bulk source bytes never enter Git or the wheel.
2. `STATE_ROOT/corpus/` owns a dedicated SQLite corpus database and immutable
   content-addressed raw snapshots. It stores source rows, imports, rejects,
   coverage, derived opportunities, and rebuildable projections. One corpus row
   is not one append-only Hapa event.
3. The private append-only ledger owns curator triage and Card-candidate marking
   actions only. Those actions are `local_private`, export `never`, versioned,
   and idempotent. A rescan can rebuild candidates without erasing decisions.
4. Existing public/Card-plane governance remains the only route toward a real
   Card or publication. Bulk import, scoring, triage, and draft generation have
   no publication or accepted-for-teaching side effect.

### Source and truth vocabulary

- `interwiki_title_alignment` is a direct source observation, not an exact
  lexical mapping.
- `coverage_unknown` and `mapping_gap_candidate` are the only absence-like
  states justified by title coverage alone.
- `lexical_gap_hypothesis` requires a source lexical sense, a target
  `free_paraphrase` classification, independent lexical evidence, independent
  usage/corpus evidence, and no unresolved evidence obligation. It remains a
  hypothesis.
- `reviewed_expression_opportunity` remains candidate content. Bilingual or
  community review is separately attributed and scoped.
- `resource_gap` routes to data repair, never a learning Card.
- `card-candidate-brief` is proposal-only, `candidate_only: true`,
  `accepted_for_teaching: false`, and `publication_status: not_published`.

The contracts do not use `translation_equivalent`, `untranslatable`, or
`inexpressible` as machine outcomes. The older curated mapping vocabulary stays
backward-compatible; the bulk-data validators impose this stricter source
boundary.

### Contract spine

The feature spine starts with eight closed JSON Schema 2020-12 documents:

- `dataset-snapshot.schema.json`
- `dataset-import-receipt.schema.json`
- `corpus-edge.schema.json`
- `corpus-coverage.schema.json`
- `expression-opportunity.schema.json`
- `opportunity-score.schema.json`
- `opportunity-triage.schema.json`
- `card-candidate-brief.schema.json`

`hapa_language.data_contracts` supplies dependency-free semantic validators for
the highest-risk edge, opportunity, and Card-brief boundaries. Future storage,
API, CLI, and UI adapters must consume these canonical contracts rather than
inventing weaker states.

### Identity and normalization

Raw source text, source direction, file/blob/line lineage, license, and snapshot
version are immutable evidence. NFC identity/display values remain separate
from derived search folds, transliteration, tokenization, and segmentation.
Stable opportunity identity binds the directed language pair and exact source
lexical-sense version; rescoring does not silently replace evidence or review.

### Backup and failure behavior

Corpus snapshots and raw artifacts are outside backup v2. A later explicit
full-data backup version/scope must include the corpus database, every required
raw byte, source catalogs, README/license evidence, manifests, import/QA/diff
records, and applicable private decisions. Until that scope verifies all bytes,
the UI/API/CLI must not say the language foundation is fully backed up.

Import and activation are staged, bounded, deterministic, and reversible.
Malformed, non-main-namespace, corrupt, conflicting, rights-unknown, or
incomplete evidence is quarantined without mutating the prior active snapshot.

## Rejected alternatives

- Package raw dictionaries in Git/wheels: rejected for size, update, rights,
  and mutable-state boundaries.
- Store one signed event per source row: rejected for ledger scale and because
  ingestion observations are not learner/governance actions.
- Treat reciprocal title rows as lexical equivalence: rejected because
  Wikipedia topic alignment is not sense alignment.
- Treat a missing edge as a lexical gap: rejected because source coverage is
  incomplete and Vietnamese/Korean target repositories do not exist.
- Generate and publish teaching Cards automatically: rejected because model and
  data integrity do not confer linguistic, cultural, or pedagogical authority.
- Use English as the alignment hub: rejected by the non-pivot product contract.

## Consequences

- The ten shipped Cards stay unchanged while the local corpus can grow and be
  rebuilt independently.
- UI, CLI, and API will need truthful local/partial/stale/quarantined,
  uncalibrated, review-required, and backup-scope states.
- Lexical/corpus licensing remains independent from WikiDict CC0 licensing.
- Scientific confidence and pedagogical value require separate projections.
- Full release requires deterministic restore and lineage proof, not merely a
  green ingest count.
