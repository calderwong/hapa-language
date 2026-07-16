# Directional expression-opportunity taxonomy

Status: frozen contract for `hlang-expression-opportunity-taxonomy`
Contract version: `hapa.language.expression-opportunity-taxonomy.v1`
Reviewed: 2026-07-16
Hapa Protocol Standards reviewed: 2026-07-16
Repository: `/Users/calderwong/Desktop/hapa-language`

## Purpose and truth boundary

An expression opportunity asks how one versioned lexical sense is realized in
one other language. It is directional: English→Japanese and Japanese→English
are separate comparisons. English is never an implicit pivot.

The contract covers English (`en`), Italian (`it`), Japanese (`ja`), Chinese
(`zh`), Vietnamese (`vi`), and Korean (`ko`). Their ordered Cartesian product,
excluding same-language pairs, is exactly 30 directions. Every opportunity ID
binds:

- source language;
- target language;
- source lexical-sense ID;
- source lexical-sense version; and
- source part-of-speech identity; and
- explicit comparison-scope ID.

A new sense version, direction, part-of-speech identity, or scope creates a
different opportunity ID. Rescoring does not change identity. The deterministic examples returned by
`direction_identity_examples()` are engineering fixtures only and carry no
linguistic claim.

WikiDict contributes two source-observation kinds:
`interwiki_title_alignment_only` and
`monolingual_title_membership_only`. They can support `alignment_seed` and
nothing stronger. A row, reciprocal row, README count, or missing title is not
a lexical-sense mapping, a usage attestation, or proof of expression absence.

## Realization vocabulary

The classifier must choose one of these labels. Every evidence fact binds the
exact opportunity ID, a declared scope ID, and—when it supports a target
claim—the exact realization under review:

| Label | Meaning at this contract boundary |
| --- | --- |
| `exact_lexeme` | Evidence supports a target lexeme for the scoped sense. |
| `lexicalized_mwe` | A conventional multiword expression realizes the sense. |
| `broader` | The target realization covers a broader semantic range. |
| `narrower` | The target realization covers a narrower semantic range. |
| `partial_overlap` | The target realization overlaps but leaves residuals in both directions. |
| `target_colexifies_senses` | One target form conventionally groups senses distinguished at the source. |
| `productive_morphology_or_grammar` | Productive morphology or grammar carries the distinction. |
| `free_paraphrase` | A compositional, non-lexicalized paraphrase is the supported target route. |
| `borrowing_or_transliteration` | A borrowing or transliteration is the supported scoped route. |
| `culture_referential_lacuna` | Evidence points to a culture-referential practice or category mismatch requiring scoped review. |
| `no_evidence` | Current eligible evidence does not support a realization classification. |
| `resource_gap` | Required data is absent, unusable, or outside the licensed local corpus. |

`no_evidence` remains an obligated `mapping_gap_candidate`. `resource_gap`
routes to `data_repair`, cannot enter Card drafting or publication, and can
never authorize a learning Card.

## Evidence roles and promotion

Evidence facts are immutable, independently identified records. Each carries
the opportunity ID, declared scope ID, applicable target realization, source
revision, and an `independence_key` naming declared source custody. The closed
kinds and role allowlists are:

| Kind | Permitted role |
| --- | --- |
| `interwiki_title_alignment_only` | Alignment seed only. |
| `monolingual_title_membership_only` | Alignment seed only. |
| `independent_lexical_sense_pos` | Source-sense/POS identity and/or target realization. |
| `independent_usage_corpus` | Usage corroboration. |
| `bilingual_review` | Attributed review decision, optionally target-realization review. |
| `counterevidence` | Counterevidence only. |

A `lexical_gap_hypothesis` is valid only when all of the following hold:

1. target realization is `free_paraphrase`;
2. independent lexical-sense/POS evidence supports source-sense identity and
   target realization;
3. independent usage/corpus evidence supports usage corroboration;
4. lexical and usage evidence use disjoint source-custody keys;
5. no evidence obligation remains; and
6. the record remains `bilingual_review_required` or
   `adjudication_required`.

WikiDict facts do not satisfy either corroboration channel. A
`reviewed_expression_opportunity` requires the same independent channels plus
an attributed `bilingual_review` fact and
`bilingual_reviewed_candidate` status. Technical validation proves internal
contract consistency and that declared source-custody keys are independently
referenced. The later source catalog must authenticate those references,
licenses, and scopes. Neither result establishes community authority, cultural
truth, or teaching effectiveness.

## Append-only lifecycle

The primary route is:

`seeded → review → candidate_drafting → publication`

`data_repair` is a non-Card branch. Review can receive new evidence or return a
draft/publication to review without deleting prior facts. The transition table
is:

| From | Allowed next stages |
| --- | --- |
| `seeded` | `seeded`, `review`, `data_repair` |
| `review` | `review`, `candidate_drafting`, `data_repair` |
| `candidate_drafting` | `candidate_drafting`, `review`, `publication`, `data_repair` |
| `publication` | `publication`, `review`, `data_repair` |
| `data_repair` | `data_repair`, `review` |

Each revision has a monotonic integer, a unique decision ID, and the SHA-256
digest of the exact normalized predecessor. Evidence facts are cumulative and
immutable. Governed receipt IDs occur only on publication revisions and cannot
be replayed by a later publication. Resolved obligations,
counterevidence dispositions, truth status, realization, review status, and
route change only by appending a new revision. Changing an earlier fact breaks
either cumulative-fact validation or the next digest link.

Every counterevidence fact has one current disposition: `unresolved`,
`blocking`, or `adjudicated_nonblocking`. A reviewed disposition references
realization-bound bilingual-review evidence. Card drafting and publication
require zero evidence obligations and require every counterevidence fact to be
`adjudicated_nonblocking`.

`publication` means a governed handoff recorded with an external receipt. This
taxonomy module never creates a Card, publishes an event, or acknowledges a
feed. Every revision remains `candidate_only: true`,
`accepted_for_teaching: false`, and `publication_side_effect: false`. Existing
Card-plane governance owns the separate publication and teaching-acceptance
decisions.

## Per-language review guidance

These are review obligations, not tokenizer rules. The later text-adapter Card
owns implementation details.

| Language | Do not collapse during review |
| --- | --- |
| English | Phrasal verbs, light-verb constructions, register, dialect, and count/mass distinctions. |
| Italian | Clitics, inflection, gender/number, regional usage, stress, and lexicalized phrases. |
| Japanese | Script variants, segmentation, counters, honorific/register choices, mimetics, and productive constructions. |
| Chinese | Script/variety scope, word segmentation, classifier/aspect constructions, register, and regional usage. |
| Vietnamese | Syllable spacing versus lexical units, classifiers, compounds, register, and regional varieties. |
| Korean | Spacing, agglutinative morphology, speech level/honorifics, compounds, and regional usage. |

The same checklist applies directly to every ordered pair. No pair is inferred
through English, and token boundaries never substitute for lexical-sense
identity.

## Application-core API

`hapa_language.opportunity_taxonomy` exposes one dependency-free contract:

- `taxonomy_fixture()` returns the frozen machine vocabulary;
- `direction_identity_examples()` returns all 30 deterministic identities;
- `make_opportunity_id()` binds direction, exact source-sense version, and
  comparison scope;
- `validate_opportunity_revision()` validates one detached revision;
- `opportunity_revision_digest()` hashes its normalized complete form; and
- `validate_opportunity_history()` enforces identity, transitions, cumulative
  evidence/receipts, counterevidence decisions, monotonic revisions, and
  predecessor digests.

Downstream discovery, ranking, API, CLI, UI, and Card-forging work must call
this application-core contract rather than duplicating labels or weakening its
gates.

## Limitations

- The fixtures validate software behavior, not a claim about any language.
- Source-catalog licensing, acquisition, sense indexing, usage indexing,
  classification, calibration, ranking, and human review are separate board
  Cards.
- Evidence `source_id`, `scope_id`, and `independence_key` values are declared
  references until the source-catalog Card validates their exact records.
- A passing history validates internal lineage. It cannot prove that relevant
  evidence was not omitted.
