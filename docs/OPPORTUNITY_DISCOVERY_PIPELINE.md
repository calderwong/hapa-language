# Opportunity discovery evidence pipeline

Status: implemented local discovery substrate; production evidence debt remains explicit  
Reviewed: 2026-07-16  
Board cards: `hlang-lexical-evidence-source-catalog`, `hlang-sense-enrichment-index`, `hlang-usage-evidence-index`, `hlang-concept-alignment-graph`, `hlang-gap-candidate-ensemble`, `hlang-gap-artifact-filter`, `hlang-gap-realization-classifier`

## Outcome

Hapa Language now has a deterministic, dependency-free path from source-bound lexical and usage observations to candidate-only expression-gap classifications. The implementation covers all 30 directed pairs among English, Italian, Japanese, Chinese, Vietnamese, and Korean. It never uses English as a hidden pivot.

The current production result is deliberately **not** a linguistic result: all 30 directions return `resource_gap`, zero candidates, and zero lexical-absence or inexpressibility claims. The canonical catalog has closed planning coverage, but the independent lexical, usage, morphology, and pronunciation sources remain unacquired. The acquired WikiDict artifact is an alignment seed only and cannot be admitted as lexical-sense or usage evidence.

Synthetic fixtures exercise the machinery. Their records are marked `synthetic_fixture_not_linguistic_evidence`; their classifications are `fixture_test_only`, ineligible for opportunity revision, teaching, or publication.

## Local pipeline

1. `OpportunityEvidenceIndex` stores immutable lexical senses, exact usage spans, and direct sense-to-sense alignment edges in a bounded SQLite index.
2. Source bindings retain the source identifier, revision, artifact digest, record locator, independence key, role, rights, attribution, export policy, and backup policy.
3. The concept graph keeps sense and entity identity separate. It does not collapse everything onto lemmas or an English pivot.
4. `GapDiscoveryEngine.discover_pair()` runs exactly eight generator families for a direct source/target direction.
5. `filter_candidate()` blocks entities, namespaces, numeric pages, artifacts, variants, weak independence, missing evidence, truncation, counterevidence, and unsupported MWE, morphology, culture, register, region, community, frequency, or dispersion branches.
6. `classify_candidate()` returns one closed realization label with explicit evidence obligations and no authority to teach or publish.

The eight generator families are:

- `direct_asymmetry`
- `cycle_asymmetry`
- `sense_split_merge_colexification`
- `hypernym_mismatch`
- `mwe_paraphrase_compression`
- `morphology_syntax`
- `translation_entropy`
- `local_embedding_csls_stability`

Local embedding/CSLS is truthfully `unavailable_resource_gap` until a pinned local model, index, and stability run exist. It never emits a placeholder model score. Translation entropy currently uses a deterministic, integer alternative-dispersion proxy and does not pretend that source-bounded raw frequencies are cross-language comparable.

The realization vocabulary is `exact_lexeme`, `lexicalized_mwe`, `broader`, `narrower`, `partial_overlap`, `target_colexifies_senses`, `productive_morphology_or_grammar`, `free_paraphrase`, `borrowing_or_transliteration`, `culture_referential_lacuna`, `no_evidence`, and `resource_gap`.

## Contracts and storage

The Python interfaces live in `hapa_language/opportunity_evidence.py` and `hapa_language/gap_discovery.py`. Their public construction and validation boundaries are:

- source/entity/frequency/dispersion constructors and validators;
- lexical-sense, usage-evidence, and alignment-edge constructors and validators;
- bounded `ingest_*`, `query_*`, `get_*`, concept-graph, and integrity operations;
- catalog completion and 30-direction production-readiness reports;
- candidate, filter-result, and classification validators.

`schemas/opportunity-discovery-record.schema.json` closes the nine persisted or exchanged record families. Runtime validators remain authoritative for digest recomputation, catalog custody, exact adapter selection, source independence, and cross-record integrity.

SQLite files use an application identifier and schema version, WAL, full synchronous writes, foreign keys, immutable-row triggers, regular-file checks, and owner-only creation permissions. Streaming ingestion is chunk-bounded and rolls back the complete transaction on a rejected record. Exact replays are idempotent; identity conflicts fail closed.

## Production receipt

The canonical catalog digest is `d3c3761fac0407f2cebc51124ecbfb8bc6273e91ff29c6b1233c571538a999b5`. Catalog completion records 6 languages, 7 evidence roles, 42 coverage cells, 9 sources, 30 directed pairs, and 8 generator families. Its evidence digest is `916c9aa2bd9b08e005ceeb29cd167c0fcd4fd034505bbb8fc2ed9da788f65c47`.

The deterministic production-readiness report digest is `36684137bf90fcf37497d0b82012abe6d1ee75f9f6495561ea28baa08cc8fc42`. Every direction is routed to `data_repair`; every generator is unavailable; every model score is null; and the run uses no network or publication side effect. The compact committed audit is `docs/audits/2026-07-16-opportunity-discovery-production-readiness.json`.

## Verification

Run:

```sh
PYTHONPYCACHEPREFIX=/tmp/hapa-language-pycache python3 -W error::ResourceWarning -m unittest \
  tests.test_opportunity_discovery \
  tests.test_verification_schemas \
  tests.test_evidence_catalog \
  tests.test_language_adapters \
  tests.test_opportunity_taxonomy
```

Production discovery becomes eligible to emit candidates only after the catalog's source-acquisition cards produce locally verified, rights-closed evidence with independent lexical and usage channels. Even then, candidates remain review inputs; they are not teaching truth or Card authority.
