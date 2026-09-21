# Hapa Language · Meaning Cards — canonical product requirements

Version: 0.1  
Status: implementation contract for the complete prototype  
Derived from: Consolidated Requirements v2.0 + v0.2  
Source audit: [SOURCE_REVIEW.md](SOURCE_REVIEW.md)

## Product definition

Hapa Language is a local-first multilingual learning world where living Cards reveal how languages and communities divide, construe, embody, and teach human meaning. It does not route every comparison through English or pretend that translation produces identical concepts.

Cards assemble evidence-backed graph objects into short, playful learning missions. A Card can improve learner understanding, produce private evidence of recognition or production, invite a reviewable contribution, and—only through consented aggregate evidence—improve a later lesson.

The system must always be able to answer:

1. What scene, distinction, or communicative act is in view?
2. How does each scoped language/community express or partition it?
3. What does this learner demonstrably understand, and with what uncertainty?
4. What accountable value did this interaction create?

## Product principles

1. No privileged pivot language.
2. Concept-first, not concept-only; technically, meaning-graph-first.
3. Preserve overlap, difference, ambiguity, and semantic residuals.
4. Treat concepts as revisable hypotheses and knowledge as scoped claims.
5. Separate cultural/linguistic evidence from teaching-effectiveness evidence.
6. Keep private learner struggle separate from public contribution.
7. Make disagreement and unavailable evidence visible.
8. Derive Card quality, levels, affixes, mastery, and XP from useful evidence—never decoration.
9. Give humans and agents the same UI/API/CLI feature spine and truth states.
10. Apply Hapa's order: Integrity > Flow > Form > Decoration.

## People and authority

Supported roles are learner, teacher, bilingual informant, cultural contributor, validator, writer, researcher, and curator. One person may hold several roles, but one invisible lane must not originate, verify, approve, and settle a culturally consequential claim.

Regional and minority-language communities retain authority over their scoped usage. Reputation is domain-specific. Majority voting may prioritize work or compare lesson clarity; it cannot erase a dialect, minority view, or well-evidenced disagreement.

## Complete Prototype 0.1 scope

Prototype 0.1 is complete when it provides:

- ten candidate/inference Cards covering the required semantic stress cases, each with an inspectable source registry and evidence gaps;
- one complete three-to-ten-minute first-Card loop;
- a plural meaning graph, scoped claims/evidence, and Card manifests;
- private profiles, attempts, multidimensional mastery, XP, and delayed review;
- proposal-only contribution, review, dispute, retraction, and curated-view behavior;
- signed append-only local history, selective export/import, and deterministic two-peer reconstruction;
- visible offline, stale, conflict, missing-media, retry, rebase, and discard states;
- a Hapa Neoblade web UI, authenticated loopback API, JSON CLI, and shared golden tests;
- documentation, security/privacy boundaries, backup/restore, a launcher, Hapa manifest, board, and ecosystem registration;
- a working, truth-labeled Hypercore selective-replication path; unavailable/degraded behavior is a runtime fallback, not acceptance equivalence.

The release does not claim that its ten candidates are accepted teaching canon, that local fixtures prove pedagogical improvement, or that a broad public peer network exists.

## Meaning graph

The minimum durable objects are:

- meaning field, concept hypothesis, contrast set;
- semantic frame, participant/role, and language-specific construal;
- lexeme, lexical sense, expression, form, script, pronunciation, prosody;
- construction and nested/constrained construction slots;
- communicative act, cultural practice, regional variety, and register;
- embodied form, contextual embodied use, and recorded performance;
- claim, evidence, scope, confidence, validation facet, dispute, and curated view;
- example, misconception, lesson, lesson variant, and prerequisite;
- Card manifest;
- learner profile, learning event, trajectory, mastery dimension, and review schedule;
- contribution, attribution, license, consent, and provenance;
- signed event, version, ancestry, artifact, availability, and sync metadata.

The semantic stack supports scene/frame, contrast, construal, pragmatic, affective, embodied, expression, and residual/uncertainty layers. NSM explications, feature bundles, frames, embeddings, examples, and narrative explanations may coexist as versioned representations. None is universal ground truth.

## Claims and evidence

Every nontrivial linguistic or cultural relationship is representable as a claim with subject, relation, object, language, region, community, age group, register, interaction context, medium, time, author, evidence, confidence, validation facets, and competing/superseded/retracted links.

The absence of one compact lexical equivalent never means a meaning cannot be expressed. Paraphrase, construction, discourse, gesture, prosody, and context may distribute the work differently.

Validation facets may coexist: candidate, machine-inferred, community-attested, expert-reviewed, corpus-supported, disputed, deprecated, and accepted-for-teaching are not forced into one lossy linear state machine.

Machine output proposes candidates. It cannot directly accept teaching knowledge. Technical replica convergence never implies semantic agreement.

## Card contract

A Card is a stable, versioned manifest that references graph objects for one pedagogical purpose. It contains:

- focal entity or contrast and intended outcome;
- languages, scopes, frames, construals, constructions, forms, and residuals;
- sources, claims, evidence, licenses, confidence, and truth state;
- cue, practice protocol, mechanic/effect, misconception, guardrails, preserve note, and falsifiable success test;
- lesson sequence/variants, prerequisites, contribution invitation, and delayed review;
- learner-data policy, availability, version, ancestry, and sync metadata.

Supported types are Concept, Contrast, Construction, Gesture, Sound/Script, Pragmatic, Bridge, Bilingual Writer, and Discovery Cards.

Card presentation supports chip, mini, standard, detail, and hero forms with one identity. Quality and rarity are derived from completeness, evidence, review, reuse, and successful outcomes. `No Card`, insufficient evidence, conflict, missing, not applicable, unresolved, unauthorized, and unsupported are valid results.

## Constructions and parsing

Fixed, partially schematic, and fully schematic constructions are first-class objects. Slots record agreement, optionality, ordering, and constraints on lexical items, semantic types, participant roles, morphology, syntax, register, prosody, nested constructions, and recursion. Lexical, morphosyntactic, semantic, pragmatic, and prosodic fixedness remain separate dimensions rather than one universal score.

Candidate parsers are pluggable and may return ranked alternatives with the evidence and heuristic that produced each ranking. A longest-match or fixed-slot heuristic never becomes canonical knowledge. Word/form mastery and construction mastery are recorded separately.

## Identity, mapping, and evolution

Durable public objects use globally unique stable native identifiers and explicit version/ancestry. External identifiers are mappings, not replacements for native identity. External matches are typed as exact, close, overlapping, broader, narrower, derivational, analogous, disputed, or explicitly non-equivalent/untranslatable.

Imported vocabulary and examples retain source identifier, source version, attribution, license, and modification status: original, adapted, translated, or otherwise derived. Durable addressable objects avoid anonymous blank-node identity. Unknown forward-compatible extensions survive read/write and import/export round trips. Local indexes cover generic entity, concept, relation, language, region/community, register, pronunciation, construction, contrast, claim facet, confidence, contributor, source/license, Card, lesson, privacy/export class, ancestry, event/feed position, and artifact availability; measurements may justify additions or removals.

## Learning loop

Each lesson can:

1. Ground a scene, image, sound, dialogue, or gesture without starting from English.
2. Elicit the learner's existing model in any known language.
3. Record a conceptual-transfer hypothesis without treating it as fact.
4. Reveal the target contrast space and construal.
5. Introduce relevant forms, constructions, pronunciation, prosody, and embodiment.
6. Preserve shared meaning and residual non-equivalence.
7. Require recognition or production in a novel context.
8. Ask the learner to teach the distinction back.
9. Record recognition, production, conceptual interpretation, pronunciation/gesture where relevant, confidence, and evidence strength separately.
10. Invite an attributed example, correction, scope, explanation, or disagreement.
11. Schedule delayed recall and transfer.

A trajectory may contain initial interpretation, confidence, attempt, error/hesitation, intervention, revised interpretation, novel application, delayed recall, and spontaneous later use. Form errors and conceptual-framing errors remain distinct.

## Learner ownership and progression

Raw transcripts, audio/video attempts, hesitation patterns, and mastery evidence are local/private by default. Public contribution requires explicit, minimized, scoped consent and is attributable or intentionally pseudonymous. Before potentially irreversible peer publication, the person sees the audience, payload, license, identity mode, withdrawal limits, and acknowledgement state. Aggregate research uses separately consented derivatives and cannot silently expose small cohorts or sensitive attributes.

Withdrawal is application-layer and auditable: unpublished intents can be deleted; published knowledge receives a retraction/tombstone and curated views stop serving it; media pointers/keys are withdrawn where lawful and technically possible. Replicated bytes may remain with prior peers, so the product never promises cryptographic erasure it cannot deliver. Legal/privacy requests retain a redacted custody receipt without preserving prohibited content.

The Character Sheet/portfolio tracks evidence-backed recognition, production, pronunciation, cultural nuance, gesture interpretation, confidence, retention, ability to teach, and misconceptions by concept and language.

Learning, teaching, and discovery/contribution credits are distinct append-only, reversible evidence ledgers. Incomplete, duplicated, unverified, or out-of-scope activity earns no credit. A repair followed by successful retest can earn both discovery and repair evidence. Contribution value derives from novelty, evidence quality, independent validation, evidenced reuse, verified correction, resolved ambiguity, lesson impact, and delayed-retention improvement—not volume.

Priority remains inspectable: functional communicative leverage, compositional leverage, conceptual divergence, transfer risk, social-misunderstanding risk, cultural-perspective gain, emotional leverage, personal relevance, evidence confidence, retention gain, bridge strength, and interaction cost stay visible as separate factors.

The Today mission is a deterministic preview, not a stored learning decision.
Due review, unresolved coded misconception, and supported evidence-gap
obligations rank before adjustable growth utility. The preview uses one explicit
time boundary, exact integer basis-point arithmetic, stable candidate-code
tie-breaking, and no browser-side recomputation. Unknown evidence stays visible
as neutral/full-uncertainty rather than becoming confidence. All exact supported
known-language matches are shown as plural bridge context; none is promoted to
a pivot. Changing a weight can reorder only the growth lane and cannot outrank
an active fixed obligation.

## Multimodal behavior

Gesture functions are multi-label. Conventional gestures, spontaneous co-speech gestures, pedagogical mnemonics, pantomime, and signed-language forms remain distinct. Signed languages are languages.

Video precedes pose extraction. Speech, translation, prosody, hands, head, gaze, face, posture, preparation, stroke, hold, retraction, hypothesized function, and cultural interpretation are parallel time-aligned tiers. Alignment can target syllables, words, constructions, stress events, intonation units, pauses, discourse moves, participant turns, and scene events. Raw media, derived pose, annotations, and claims version separately.

Embodied claims scope region, community, age group, register, interaction type, emotional force, offensiveness risk, medium, and time. Observation, cultural interpretation, imitation, and context-appropriate production are separate mastery dimensions. Camera/microphone capture is optional, consented, retention-controlled, and usable in a truthful degraded mode.

## Local-first and peer behavior

The local event ledger owns origin history. Current views are rebuildable projections. Events include stable identity, per-feed sequence/revision, correlation/causation, actor attribution, previous digest, content digest, signature, privacy class, and version.

Knowledge events do not use silent last-write-wins. Concurrent claims coexist until scoped, challenged, cited, merged where compatible, superseded, or retracted. Each artifact class declares its merge strategy: immutable event union, explicit claim decision, parent-checked lesson/Card revision, set assertion/retraction, or bounded CRDT for actual concurrent text/layout work. Presentation preferences may use simpler merge rules.

Peers can selectively export/import Card, community, or learning-path feeds; verify integrity and ancestry; work offline after synchronization; reconstruct equivalent Card history; and retain intelligible partial Cards when linked media is unavailable. Private learner feeds are never exported by default.

Deletion is never silent history rewriting. Retractions and tombstones retain auditability; privacy/legal withdrawal redacts protected payloads and withdraws media access where possible while retaining the minimum non-sensitive custody fact.

JSON-LD is the validated boundary projection. Hypercore is the documented feed direction. CRDTs are used only for actual concurrent document/layout/annotation editing, not to erase epistemic disagreement.

## Aggregate-to-lesson feedback loop

Separately consented, cohort-safe aggregate evidence may propose a versioned lesson revision. The proposal records its sample boundary, comparison, uncertainty, consumed event classes, excluded private fields, author, and review status. A teaching reviewer may accept it into a curated lesson view without changing cultural claims. The deterministic lesson selector can then serve that reviewed version to a later eligible learner and explain why; the baseline remains available. Until delayed-transfer evidence exists, the system says the lesson is *adapted from aggregate evidence*, not *proven better*.

## Product spaces

The Hapa Neoblade UI provides:

- Today / Current Mission;
- resident Why-this-next disclosure with `R/M/E/T`, twelve server-evaluated
  factor controls, bridge context, and preview/policy digests;
- Language and Quest Map;
- Card Library with resident evidence inspector;
- Hand and Deck Builder;
- Practice Room and Conversation/Voice controls;
- Character Sheet and delayed Review queue;
- Contribution and Evidence Review Studio;
- Sources, Sync/Recovery, Docs, Privacy, and Settings.

The first screen makes the next meaningful action obvious. Selection reveals its consequence immediately. Work longer than one second displays a state. Color/motion never carries status alone. Keyboard, focus, captions, contrast, forced colors, responsive behavior, and reduced motion are release gates.

## API and CLI

The service binds to loopback by default. `/health` is public. `/capabilities` and `/v1/*` are authenticated. The first-party loopback UI automatically creates or resumes a same-origin HttpOnly session with no code lookup or paste, and browser mutations require CSRF protection; API clients use a local bearer token. Credentials never appear in URLs or public status.

The JSON CLI and API expose the same IDs, transitions, receipts, errors, and dry-run behavior for health, capabilities, status, Cards, graph, learner profile, lessons, practice, progress, reviews, contributions, events, import/export, sync, backup/restore, audit, and server lifecycle.

Smoke output contains `ok`, `run_id`, `steps_results`, `tasks`, `downloads`, `duration_seconds`, `error`, and `provenance`.

## Ten candidate Cards

The initial semantic slice is a product-team selection with evidence class `inference` until its per-Card source anchors, scopes, and gaps pass the source-registry audit:

1. Japanese ko/so/a spatial deixis.
2. Containment/support multilingual discovery lab.
3. Rice plant/grain/cooked-food/meal partitions.
4. Italian `magari` emotional gradients.
5. Italian `mi manchi` participant perspective.
6. Italian `ci vuole` construction slots.
7. Japanese request framing.
8. Scoped Italian `mano a borsa` gesture performance.
9. Italian `casino`/`casinò` and Japanese `カジノ`.
10. Regional Italian `mo`/`ora`/`adesso`.

All start candidate/not accepted for teaching. Each records missing native/community review, licensed audio/video, corpus evidence, or regional scope explicitly.

## First complete Card gate

One Card must open without a designated English source; keep concept, sense, construction, pronunciation, and gesture separate; demonstrate difference and residual; display scope, sources, confidence, uncertainty, validation, provenance, and license; teach in under ten minutes; elicit prior knowledge; record mastery dimensions and teach-back separately; accept a proposal without changing teaching knowledge; keep competing claims; reopen offline; transfer signed history to a second peer through Hypercore; keep learner data private; and produce, review, select, and serve a versioned later lesson from only consented cohort-safe aggregate evidence.

## Explicit non-goals for 0.1

- A universal meaning ontology or perfect deterministic translation.
- Mandatory NSM, RDF storage, SPARQL, Graph CRDT, DID replacement, universal parser, or pose recognition.
- Global voting as language truth.
- Automatic community acceptance of model or learner contributions.
- Publishing raw learning transcripts or recordings by default.
- Treating all gestures as dictionary symbols or signs as gestures.
- Claiming pedagogical superiority without a real, ethically designed study.
- Shipping thirty gold Cards before community and licensing evidence exists.

## Activated local data-foundation quest

After the verified Prototype 0.1 loop, the user activated board milestones
M7–M9. The application must now add a fully local, reproducible, backed-up data
foundation for Italian, English, Japanese, Chinese, Vietnamese, and Korean,
followed by catalog-driven language expansion. Bulk source bytes and corpus
indexes live under `HAPA_LANGUAGE_STATE_ROOT`, outside Git and wheels; the ten
curated candidate Cards remain immutable packaged content.

WikiDict is used as CC0 interwiki-title seed evidence, not as a sense dictionary.
A row never asserts lexical equivalence and a missing row never asserts lexical
absence. Opportunity discovery across all 30 directed language pairs must add
separate lexical-sense and usage/corpus evidence, preserve counterevidence and
uncertainty, and keep pair-specific scientific confidence separate from
inspectable pedagogical value.

Programmatic output may create a private triage record and a deterministic
review-required Card candidate brief. It cannot accept teaching knowledge,
claim community authority, or publish. The complete capability must share one
core across UI, API, and JSON CLI and must prove immutable source lineage,
offline use, full-data backup/restore, bounded failure states, documentation,
and release evidence. [ADR 0008](adr/0008-local-corpus-and-opportunity-boundary.md)
owns the custody and truth boundary.

## Next milestone

2026-09-20 human priority update: build a large false-friend and sound-alike
**research target pool** before expanding lesson engineering. This supersedes
the former 200-item discovery ordering below for unreviewed leads only, not
the evidence/review gates for teaching Cards. See [Broad target discovery](BROAD_TARGET_DISCOVERY.md).

After Prototype 0.1 proves the loop, expand from ten candidates to thirty gold Cards through independent evidence where feasible, native/community review, realistic examples, literal and natural glosses, licensed audio/video, regional scope, pronunciation, construction, misconception, delayed review, and measured learning outcomes. Automated discovery and a 200-item candidate catalog follow only after review quality remains stable.
