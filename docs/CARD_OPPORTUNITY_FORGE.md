# Card opportunity marker and proposal forge

Status: implemented local contract  
Contract versions: `hapa.language.card-opportunity-marker.v1`,
`hapa.language.card-forge-content.v1`, and
`hapa.language.card-candidate-forge.v1`  
Reviewed: 2026-07-16

`hapa_language.card_forge` is the fail-closed boundary between ranked
expression opportunities and Hapa Card governance. It can report whether a
candidate is ready for an append-only curator mark and can assemble a
deterministic proposal after that mark. It cannot create an authoritative
Card, accept teaching knowledge, publish a Claim, or fill missing linguistic
content with generated prose.

## Two explicit steps

1. `inspect_card_opportunity(opportunity, value_score, content=...)` validates
   the opportunity and rederives the value score. It returns
   `marking_allowed: true` only when all scientific, custody, content, and
   design gates pass. The route then becomes `private_curator_marking`; no
   triage decision is written by this function.
2. The existing append-only opportunity registry records an attributed
   `mark_card_candidate` action. Passing that exact action back to
   `inspect_card_opportunity` makes `drafting_allowed: true`. Only then may
   `forge_card_candidate(...)` return a validated proposal set.

The separation is intentional. Readiness inspection is deterministic and has
no mutation. Curator intent remains a local-private, export-never event in the
registry. The forge consumes that evidence but never substitutes for it.

## Gate and route contract

Every marker contains the same ordered gate set. Each gate has a boolean and
stable typed reason codes; the top-level reason list is the exact union.

| Gate | Required evidence or state |
|---|---|
| `rights` | Score rights gate, rights-cleared supplied context, source ID, and bound source inventory |
| `integrity` | Verified provenance and source integrity plus exact opportunity/score ID, pair, truth, and review bindings |
| `sense` | Exact source lexical-sense ID, source expression, and supplied sense definition |
| `evidence` | Independent lexical and usage channels, context and register evidence, pronunciation evidence when relevant, and no blocking counterevidence |
| `calibration` | Pair-specific calibrated confidence; raw or cross-pair confidence is not promoted |
| `review` | Reviewed-expression truth, bilingual-reviewed-candidate state, and explicit downstream review requirements |
| `value` | Rank eligibility, nonzero inspectable value, nonzero Card readiness, and no duplicate/superseded gate |
| `card_readiness` | Frozen mechanic mapping, supplied target expression and natural explanation, context, register, author, scope, and an explicit pronunciation-relevance decision |
| `obligations` | Zero unresolved opportunity and score evidence obligations, with exact projection agreement |
| `marker_action` | Exact `mark_card_candidate` action for this opportunity, binding all proposal evidence |

Route precedence is stable:

- a `resource_gap`, incomplete language resource, or data-repair score always
  routes to `data_repair` and cannot be marked or drafted;
- rights and integrity failures route to `hard_gate_review`;
- sense, evidence, or unresolved obligations route to `evidence_repair`;
- pair calibration and bilingual review have separate review routes;
- content/mechanic/value debt routes to `candidate_design_review`;
- a fully ready but unmarked opportunity routes to
  `private_curator_marking`;
- an exactly marked opportunity routes to `card_candidate_drafting`.

Examples of stable reason codes include
`card_forge.rights.context_not_cleared`,
`card_forge.sense.exact_sense_mismatch`,
`card_forge.calibration.pair_uncalibrated`,
`card_forge.obligations.opportunity_unresolved`, and
`card_forge.marker_action.evidence_unbound`. Callers should branch on reason
codes and `missing_content` paths, not English prose.

## Human/source content packet

`normalize_forge_content` accepts a partial packet so a UI, CLI, or API can
show typed work still required. Missing semantic fields remain `null`, empty
arrays, or an empty scope object. They are never populated from an LLM, a
dictionary title edge, or the lexical-sense identifier.

A draftable packet supplies:

- `teaching_focus`: `expression_relation` or `register_choice`;
- the source expression, target expression, exact source sense ID, and a sense
  definition;
- a natural explanation written or selected from attributable evidence;
- an explicit pronunciation-relevance decision, plus notation/system and
  evidence when pronunciation is relevant;
- a natural target-language context with source ID, evidence ID, and a true
  rights-cleared state;
- register label, scope note, and evidence;
- complete evidence and source ID inventories;
- explicit review requirements and an attributed author;
- region/community/age/register/interaction/media/time scope.

The always-required downstream review set is `bilingual_review`,
`natural_context_review`, and `teaching_curator_review`. Pronunciation adds
`pronunciation_review`; a culture-referential lacuna adds
`community_scope_review`. These are governance obligations on the proposal,
not claims that those reviews already accepted a Card.

Unknown packet fields, duplicate identifiers, invalid review names,
non-finite JSON, invalid UTF-8, and unsupported teaching foci fail closed.

## Frozen Hapa mechanic mapping

The mapping is deterministic and limited to the methods approved on the M9
board. An unmapped realization returns
`card_forge.card_readiness.target_realization_not_mapped`; it is not guessed.

| Opportunity evidence | Proposed Card type | Proposed mechanic |
|---|---|---|
| `free_paraphrase` | Bridge | `expression-compression` |
| `broader`, `narrower`, or `target_colexifies_senses` | Contrast | `contrast` |
| `lexicalized_mwe` | Construction | `phrase` |
| `productive_morphology_or_grammar` | Construction | `construction` |
| explicit `register_choice` teaching focus | Pragmatic | `usage-choice` |
| `culture_referential_lacuna` | Concept | `context` |

The generated Card mechanic uses the supplied rights-cleared context as its
cue, the supplied natural explanation as its effect, visible no-pivot and
no-absence guardrails, and an observable novel-context success test. These are
transparent lesson-design templates. They do not add linguistic facts.

## Proposal artifacts

A ready forge receipt embeds four independently validated objects:

- a `card-candidate-brief.v1` bound to the opportunity, score digest, triage
  action, graph entities, Claim proposal, sources, evidence, rights state, and
  review requirements;
- a canonical Card manifest with `candidate`/`inference` facets, local-private
  learner policy, partial availability, evidence-derived quality, and explicit
  proposal extensions;
- a plural meaning graph with independently addressable source sense, target
  realization, semantic residual, and their candidate relation;
- a scoped `machine_proposal` Claim with candidate and machine-inferred facets,
  supplied evidence, calibrated confidence, and no acceptance facet.

The Card manifest passes `validate_card_manifest`, the graph passes
`validate_meaning_graph`, the Claim passes `validate_claim`, and the brief
passes `validate_card_candidate_brief`. IDs use UUIDv5 or SHA-256 over the
normalized complete input, so replay and input-set reordering return bytewise
equivalent receipts.

All enclosing artifacts and receipts assert:

```json
{
  "candidate_only": true,
  "accepted_for_teaching": false,
  "publication_status": "not_published",
  "publication_side_effect": false,
  "authoritative_card_created": false
}
```

If any gate fails, the forge returns `status: "blocked"`, a null brief, and
three `not_generated` artifact envelopes carrying the marker reason codes. A
blocked result never contains placeholder prose disguised as lesson content.

## Validation and adversarial coverage

`tests/test_card_forge.py` covers:

- pre-mark versus post-mark state and the complete gate set;
- hard resource-gap routing;
- typed missing content and pronunciation relevance;
- rights, integrity, sense, evidence, calibration, review, value, and
  obligation denial;
- action/evidence binding;
- all frozen mechanic mappings and unmapped realization denial;
- validation of all four embedded domain contracts;
- deterministic replay under set-order changes and caller mutation;
- unknown-field, non-finite JSON, receipt/artifact tamper, publication, and
  teaching-acceptance attacks.

The module performs no filesystem, database, network, Card-plane, or
publication writes. API/CLI/UI integration must use the same service method and
the existing authenticated/CSRF/idempotency boundaries.
