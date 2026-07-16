# Data and Hapa Card model

Status: current developer reference  
Reviewed: 2026-07-15

A Meaning Card is the product's atomic learning and coordination object. Its manifest combines identity, scope, languages, learner outcome, Hapa mechanics, lesson route, graph references, truth facets, availability, privacy, sync custody, and evidence-derived quality. `schemas/card-manifest.schema.json` is the machine contract; `data/cards/c01.json` is a bounded example.

## Card grammar

- Identity is globally stable and versioned. Ancestry records parents, forks, supersession, and deprecation without rewriting history.
- Mechanics declare a cue, practice protocol, effect, misconception, guardrails, preservation note, and observable success test. Success is an observation criterion, never a mastery declaration.
- Scope keeps language, variety, community, region, register, interaction, medium, and time boundaries visible. Missing scope is uncertainty, not universality.
- Truth facets such as `candidate` and `inference` describe evidence state. Acceptance for teaching requires a governed, scoped decision and can later be suspended or retracted.
- Availability distinguishes complete, partial, and unavailable media/evidence. The application renders degraded modes explicitly.
- Learner policy defaults to local private custody. Raw attempts are not public Card content.

## Related immutable records

Claims express scoped propositions, authorship, evidence, confidence, uncertainty, competition, dissent, supersession, and retraction. Meaning graphs connect forms, construals, constructions, frames, contrasts, residuals, sources, and Claims without forcing a single pivot language. The source registry anchors license, scope, risk, and review status. Private event ledgers hold learner and consent history; public Hypercore receipts prove custody and integrity, not truth.

Every mutation returns a typed result or receipt and uses deterministic validation. API, CLI, and UI call the same service model. Unknown fields fail closed; extensions are allowed only where their contract explicitly permits them.

## Bulk corpus and expression opportunities

Large dictionary/corpus sources are not packaged Card content and do not become
one event per row. Immutable raw snapshots and a dedicated corpus SQLite store
live in separate artifact and `corpus/` custody below
`HAPA_LANGUAGE_STATE_ROOT`; small source catalogs and schemas may
ship in the package. The private append-only ledger records only curator triage
and Card-candidate marking decisions. See
[ADR 0008](adr/0008-local-corpus-and-opportunity-boundary.md).

The bulk-data contract has eight independent records: dataset snapshot, import
receipt, corpus edge, coverage projection, expression opportunity, score
projection, triage action, and Card candidate brief. A WikiDict edge is an
`interwiki_title_alignment` source observation. It cannot set translation
equivalence or lexical absence. Missing coverage begins as
`coverage_unknown`/`mapping_gap_candidate` and carries evidence obligations.

An expression opportunity is directed and sense-anchored. A strict
`lexical_gap_hypothesis` is allowed only for a `free_paraphrase` realization
with independent lexical and usage evidence and no unresolved obligation. It
still cannot self-publish or become accepted for teaching. A generated Card
brief is proposal-only and enters the existing scoped governance path.

The [local corpus store](CORPUS_STORE.md) preserves each source display form and
its exact UTF-8 bytes as evidence. NFC and case-folded search aliases are
derived fields, never identity replacements. Dataset, file, import, title,
edge, reject, coverage, opportunity, score, minimized triage-input, and current
projection tables have deterministic IDs and rebuild digests independent of
insertion order.
