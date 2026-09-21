# First Hapa Language Cards: discovery, ranking, skills, and translation

Status: proposed implementation plan; no new Cards accepted or runtime features implemented by this document

Reviewed: 2026-09-20

Implementation update: [two-pilot editorial review edition](FIRST_LANGUAGE_CARDS_REVIEW.md)
is available through UI/API/CLI. It does not complete the governed forge,
review, custody, twelve-Card coverage or first-release gates below.

Owner: `hapa-language-node`; coordination: `hapa-app-hapa-language`

## Objective and first release

Build two initial Card families: **false friends** (similar written or spoken forms with meaning or use differences) and **expression contrasts** (a concept's meaning, implications, or register require a different realization in another language). Use the same persistent Card to teach, support evidence-based language skills, and assist translation. A Card accumulates reviewed knowledge and reusable lesson improvements; an individual's practice remains private.

The first content target is **12 reviewed Cards: six false-friend and six expression-contrast Cards**, with all six current languages represented (`en`, `it`, `ja`, `zh`, `vi`, `ko`), at least six explicitly reviewed directed relations, at least two relations without English, two sound-led contrasts, and two clusters involving three or more languages. These are selection targets, never reasons to lower evidence requirements. Report shortfalls or a justified no-Card outcome. The first proof is two Cards, one per family, before expanding to twelve. Full thirty-direction production coverage is a later gate.

Start the two-Card proof with the existing C09 casino family and the user-nominated Japanese `恋の予感` / `koi no yokan` investigation. Reuse C09 identity for compatible revisions; the present C09 covers Italian/Japanese, so English needs new scoped evidence. Treat the Japanese expression as a nominated research question, not an established untranslatability fact. If evidence does not support a gap, preserve an ordinary phrase, contextual paraphrase lesson, or no-Card finding. Assess the reverse direction independently.

## Evidence audit and gaps

This audit distinguishes the Desktop checkout (`bad1b36` at inspection), the separate `hapa-language-work` checkout (`7d2eae1` at inspection), runtime receipts, and board evidence. Neither checkout is assumed to contain the other's changes. Resolve their exact commits before implementation; preserve unrelated corpus/parser changes in Desktop.

| Existing asset | What is evidenced | Reuse and remaining gap |
| --- | --- | --- |
| Desktop Prototype 0.1 | Ten candidate Cards, lesson/practice/portfolio/governance, API/CLI/UI, source registry, offline Card-plane export | Extend this feature spine; candidate content remains unaccepted |
| C09 | Italian casino/casinò and Japanese カジノ candidate, stable global ID, text lesson and explicit evidence gaps | Seed the false-friend pilot; add English scope only after review; obtain pronunciation, usage, register, and rights evidence |
| Current WikiDict staged receipt | 2026-07-01 snapshot; 14,189,722 canonical pages; 16,621,336 aliases; 14,742,118 directed topic edges; all 30 directions; 3,982,599 quarantined rows | Candidate neighborhoods and topic disambiguation only; `activation_performed`, `backup_verified`, and `restore_verified` are false; QID is not a lexical sense |
| Bulk corpus contracts | Separate corpus SQLite, immutable source lineage, expression opportunity/score/triage/brief schemas | Add false-friend and translation-residual records through explicit schema versions |
| Separate development checkout | `opportunity_evidence.py`, `gap_discovery.py`, `opportunity_evaluation.py`, registry, eight generator families, calibration/ranking contracts | Inspect, reconcile, and adapt existing code; board production run reports 30 resource gaps and zero promoted candidates; synthetic tests are not real-language validation |
| Six-language source catalog in development checkout | Lexical/usage sources planned; pronunciation/morphology coverage unknown; reviewer unavailable in the dated catalog | Re-audit per-field/per-variety coverage; do not infer that a source lock is a completed import |
| Wiktionary/Wiktextract and Tatoeba work | Source-lock/acquisition tasks and fixtures; dated comments identify custody/toolchain/capacity work still in progress | Verify exact live receipts and settled cohort before reuse; bounded independent pilot packs can precede whole-corpus completion |
| Today recommendation engine | Fixed review/misconception/evidence obligations, twelve transparent growth factors, deterministic basis-point math | Preserve obligation ordering; authoring rank must not silently replace learner ranking |
| Practice/Character Sheet | Reversible private learning credit and separate dimensions | Caller-attested observation is not independent verification; current multilingual Card scope duplicates display, not language-specific ability |
| Learning intelligence | Consented aggregate candidates, independent lesson review, withdrawal invalidation; API/CLI implemented | Browser controls, stronger observer provenance, delayed comparison, and calibrated per-language skills remain work |
| Native Hypercore + Card Plane | Optional per-bundle sidecar, immutable events, offline export and strict operator-attested receipt import | Verify per-Card custody at birth, evolving catalog support, recovery, authentic subscriber acknowledgement, and shared revision propagation |

Primary local references: [data model](DATA_AND_CARD_MODEL.md), [corpus](CORPUS_STORE.md), [Card Plane](CARD_PLANE.md), [practice](PRACTICE_EVIDENCE.md), [portfolio](CONCEPT_PORTFOLIO.md), [learning intelligence](LEARNING_INTELLIGENCE.md), [recommendations](RECOMMENDATIONS.md), and [connectivity](HAPA_CONNECTIVITY.md). Runtime snapshot receipt: `STATE_ROOT/wikidict-current-refresh/snapshots/sha256/90/909938c4abc8bf6b15b044c5f17d72cd7aa355cb3293ace8a41f9ef00023c0ae/receipt.json`. This audit read the receipt; it did not repeat its full database hash audit.

## Identification unit and taxonomy

An observation binds **language + variety + exact form + pronunciation variant + sense/construction + context + time + source revision**. Language edition of a dictionary, language of an entry, and language of its gloss are separate fields. `zh` source data must retain declared varieties; pronunciation evidence for Mandarin cannot stand in for all Chinese varieties. Similarity never establishes etymology.

Maintain two related contracts:

1. `false_friend_candidate.v1`: two or more form/sense nodes, independent orthographic and phonetic signals, scoped semantic/pragmatic contrasts, overlap counterexamples, uncertainty, and each directed transfer risk. Candidate classes: exact-written, near-written, sound-alike, mixed-script, partial-meaning-overlap, register/context mismatch, and within-language variety contrast. Within-language contrasts stay explicitly distinct from cross-language false friends.
2. `translation_residual.v1`: source sense/construction, directed target language/variety, context, candidate target realizations, best-supported alternatives, remaining losses, evidence-search coverage, and review. Classes: lexicalized word, lexicalized phrase, productive grammar, broader/narrower term, partial overlap, pragmatic/register mismatch, free paraphrase, resource gap, and unresolved.

These are proposed new contracts, not strings silently inserted into the closed v1 expression-opportunity schema. Keep strict `lexical_gap_hypothesis` requirements from ADR 0008; many valuable expression Cards will be partial overlaps or pragmatic contrasts instead. One cluster can reference several directed edges without claiming every pair contrasts: A–B and B–C evidence does not establish A–C. A three-language cluster has up to six directed teaching/translation relations, each with its own status.

## False-friend discovery methods

Use a union of candidate generators followed by evidence checks; never require both spelling and sound similarity.

| Generator | Inputs and method | Guardrail and verification |
| --- | --- | --- |
| Exact written join | Exact original forms and separately labelled NFC aliases across language entry indexes | Preserve accents, script, case, diacritics, morphology, and source bytes; folded equality is not exact spelling |
| Near-written retrieval | Character n-grams, bounded edit distance, lemma/inflection links and script-aware aliases | Language-specific retrieval thresholds; names, OCR errors, foreign quotations and short-string collisions as hard negatives |
| Sound-led retrieval | Attested IPA/readings; normalized segment features; separate stress, vowel length, tone, pitch-accent and syllable-boundary features | Keep each pronunciation/variety; romanization is retrieval evidence only; G2P/TTS output is labelled inferred and requires attestation |
| Perceptual confirmation | Licensed contextual audio, bilingual listening/confusion tasks; compare against unrelated matched controls | Acoustic similarity and spelling cannot prove perceptual confusion; test speaker/channel effects and accents |
| Meaning contrast | Sense definitions, direct bilingual evidence, examples and contextual embeddings; compare all plausible shared and different senses | Common sense overlap creates a partial false friend, not a universal mismatch; embedding distance is a proposal signal |
| Usage/register contrast | Collocations, domain/genre distribution, politeness and taboo annotations, actual misunderstandings with consent | Normalize within comparable corpora; frequency imbalance is not meaning difference; expose date and community scope |
| Human nomination | Learner/teacher/translator proposals and recurring translation errors | Minimized consented derivative; preserve disproving evidence and duplicate family links |

For initial triage only, let `O` and `P` be supported orthographic and phonetic resemblance on [0,1], `D` supported sense/context divergence, and `X` applicability of the matched context. Use `max(O,P) × D × X` as a **retrieval heuristic**, with missing channels marked unknown. It is not a probability. Keep O/P/D/X visible and never use a large product to bypass provenance or review. A pronunciation-only candidate is legitimate; it need not resemble the source orthography.

For scale, index forms once, use exact hash joins and bounded n-gram/phonetic neighborhoods, and cap nearest neighbors per form. Do not compare every corpus row to every other row. Record the cap and test recall on a separate exhaustively compared small sample. Cluster reviewed edges only after pairwise verification; store negative relations alongside positives.

## Expression-contrast discovery methods

| Generator | Opportunity signal | Main confounder to rule out |
| --- | --- | --- |
| Sense split/merge and colexification | One language uses one form where another distinguishes several concepts | Dictionary sense granularity and homonymy |
| Direct translation realization | Repeated use of phrases, grammar, explanatory additions or competing terms for a source sense | A perfectly adequate ordinary multiword expression |
| Context-controlled translation dispersion | Several target realizations for closely matched source contexts | Ordinary source polysemy, genre changes, translator style and alignment error |
| Feature-preservation analysis | Target alternatives omit agency, timing, social relationship, stance, affect or presupposition | Bad baseline translation rather than a language contrast |
| Corpus contrast | Stable collocations and pragmatic use differ even when dictionary glosses overlap | Corpus composition, quotation, rarity and sparse coverage |
| Morphology/construction analysis | A meaning is carried by aspect, particles, evidentials, honorifics, gesture or phrase construction | Looking only for an isolated target word |
| Expert/translator nomination | Repeated need for glosses or explanations in actual use | Popular internet narratives about exotic or uniquely national emotions |
| Models and graph asymmetry | Alternative paraphrases, counterexamples, neighborhood disagreement, missing mapping | Shared model bias or missing data; send to evidence search, not acceptance |

No English pivot is required. English glosses may be one disclosed source; compare source-language definitions, direct pair examples, and target-language reviewer paraphrases wherever available. Linked translations through an intermediate language remain inferred links. Missing WikiDict edges route to resource repair.

Measure **translation residual**, not an absolute property of being inexpressible. For each matched context, reviewers compare a best-supported concise target expression and an expanded explanation against these six axes:

| Axis | What the reviewer tests |
| --- | --- |
| Denotation/frame | Participants, agency, event, time, causality and presupposed situation |
| Pragmatic force | Implication, stance, indirectness and conversational function |
| Social/register | Relationship, politeness, regional/register fit and potential offense |
| Cultural context | Background practices needed for the intended interpretation |
| Affect | Emotional intensity, valence, anticipation and ambivalence |
| Naturalness/compactness | Whether the target realization works naturally under the actual translation constraints |

Rate each axis 0–4: 0 = preserved naturally; 1 = small nuance or choice; 2 = meaningful distinction needing a short explanation; 3 = substantial context/construction explanation; 4 = best examined alternative still fails the scoped rubric. Keep unknown as null. Report concise and expanded vectors separately, with alternatives examined, reviewer disagreement and search coverage. Word/character count is diagnostic only and is not comparable across scripts. A good paraphrase can reduce residual without erasing the Card's teaching value. Define scalar `information_loss` as the equal-weight mean of the first five concise residual axes divided by four; publish naturalness/compactness separately to avoid counting phrase length as cultural depth. Do not calculate the scalar until all five axes are reviewed. Optional task-specific axis weights require a named policy version.

## Source strategy

The acquisition budget for the pilot is a bounded evidence pack, not a new full dump. Retain publisher/source revision, retrieval date, exact locator, digest, license, permitted uses, language/variety and derivation for each item. Two mirrors of Wiktionary are one evidence lineage, not independent corroboration.

| Source | Planned role | Local/current limitation |
| --- | --- | --- |
| Existing WikiDict and QID graph | Topic neighborhoods, candidate starts, entity counterexamples | Already staged; no senses, pronunciation or negative lexical evidence |
| Wiktionary via pinned Wiktextract/Kaikki | Forms, senses, labels, translations, examples, pronunciation where present | Existing acquisition route; actual field coverage varies by edition/extractor/entry; audit before use |
| Tatoeba | Attributed direct sentence links and bounded usage examples | Existing source lock; contributions are not balanced frequency samples; indirect links stay inferred |
| Native dictionaries and curated lexical resources such as JMdict | Independent sense/reading checks and target alternatives | Check source lineage and record-level rights; availability is not redistribution permission |
| NINJAL corpora and other native comparable corpora | Attested Japanese usage and later language-specific frequency/register checks | Search or licensed research evidence; a website is not a bulk redistribution grant |
| CLICS/Concepticon-aligned resources | Broader hypotheses about concept colexification | Source/variety coverage differs; useful hypothesis generator, not conclusive individual sense mapping |
| Licensed natural speech | Sound-led Cards and contextual pronunciation evidence | Largest current false-friend gap; retain dialect/speaker/rights; synthetic audio is practice support only |
| Scoped reviewers and prospective learners | Adjudication, contextual fit, transfer and delayed evaluation | Availability unverified; identify scope, conflicts and cost before scheduling |

Relevant external sources were inspected on 2026-09-20. These are research inputs, not installed dependencies or downloaded corpora: [Wiktextract](https://github.com/tatuylonen/wiktextract), [Kaikki](https://kaikki.org/), [Tatoeba downloads](https://tatoeba.org/en/downloads), [NINJAL Shonagon](https://shonagon.ninjal.ac.jp/), and [CLICS](https://clics.clld.org/). PanPhon's [IPA feature representation](https://github.com/dmort27/panphon) is a candidate segment-distance component; tone, stress and perceptual testing require explicit additional treatment.

Cross-language embeddings have been used for false-friend discovery by [Uban and Dinu (2020)](https://aclanthology.org/2020.lrec-1.367/); this supports a candidate method, not a validated Hapa classifier. [Karidi et al. (2024)](https://aclanthology.org/2024.conll-1.26/) found word-level differences between colexification and distributional measures, supporting separate signals and visible disagreement.

The casino seed needs careful scope: [Treccani](https://www.treccani.it/vocabolario/casino/) records several senses, including colloquial confusion and gambling-related usage. Do not teach the oversimplified universal rule that Italian casino can never relate to gambling. Pronunciation and register must be attached to the specific form/sense. The inspected [Kotobank entry for 恋の予感](https://kotobank.jp/word/%E6%81%8B%E3%81%AE%E4%BA%88%E6%84%9F-751909) describes a song title; it is an entity-filter counterexample, not evidence for the proposed emotional concept. The pilot must obtain ordinary contextual uses and Japanese reviewer analysis before endorsing a definition such as anticipation that love may develop.

## Ranking system

Three queues serve different decisions:

1. **Research/discovery:** what to investigate next, including valuable uncertain candidates and underserved pairs.
2. **Reviewed catalog/editorial:** what Cards offer the strongest documented value for a named purpose.
3. **Private learner next lesson:** existing obligation-first Today policy, then fit to goals, known languages and observed needs. Do not export this ranking or replace its R/M/E gates.

First apply eligibility states: resource repair, evidence gathering, review required, reviewed Card candidate, accepted-for-teaching, suspended/retracted. Teaching requires its scoped acceptance; sound-led teaching additionally requires attested pronunciation and usable licensed audio or an explicitly text-only lesson that makes no listening claim. Translation selection requires accepted, current, scope-matching guidance. High utility cannot override these gates.

Store a full vector on 0–100 (integer basis points internally), each with evidence IDs, method, uncertainty/range, review state, language/domain scope and policy version:

| Code | Factor | Measurement |
| --- | --- | --- |
| F | Functional application | Attested encounter likelihood and within-domain dispersion, normalized within the source/variety cohort |
| H | Avoidable misunderstanding | Context-specific confusion likelihood × consequence, separately exposing the two inputs |
| I | Translation information loss | Reviewed concise residual score above, retaining expanded alternatives |
| C | Cultural/perspective value | Review rubric for explaining context and more than one plausible interpretation; not ranking cultures |
| T | Transfer/composition | Distinct new situations/constructions the lesson helps explain, with evidence or labelled hypothesis |
| L | Language reuse | Independently supported directed relations, capped at six for the pilot score; no raw population or title counts |
| A | Assessment usefulness | Ability to construct observable recognition, use, transfer and delayed tasks; not proven item discrimination until measured |
| X | Translation usefulness | Attested translation error reduction potential and actionable target alternatives |
| R | Card readiness | Evidence-linked completion of lesson, examples, accessibility, reviewed media and contracts |
| K | Review/production cost | Estimated bounded effort, declared separately; lower cost is favorable |

Evidence quality `Q`, calibration/confidence, disagreement, freshness, retrieval similarity and privacy/rights eligibility remain separate metadata. Do not mix probability of a linguistic claim with its learning value. Do not reuse v1 `p_gap_bp` for false-friend probability. Publish `probability: null` when uncalibrated; retain labelled heuristic scores. The existing six-language score implementation is reused through a versioned adapter/migration, not silently reweighted.

Initial editorial weight profiles (proposal v1; each row sums to 100):

| Profile | F | H | I | C | T | L | A | X | R | 100−K |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Teaching/culture | 15 | 15 | 15 | 15 | 10 | 10 | 10 | 0 | 5 | 5 |
| Assessment/skills | 10 | 10 | 5 | 10 | 15 | 10 | 25 | 0 | 10 | 5 |
| Translation aid | 15 | 20 | 20 | 5 | 5 | 5 | 0 | 20 | 5 | 5 |

`U_profile = sum(weight × value) / 100`. In basis points, weights total 10,000; divide the integer numerator by 10,000 with decimal round-half-up. Missing utility factors display a neutral midpoint with full range [0,100] and explicit missingness; report score interval and measured-factor coverage, never silently renormalize around missing factors. Unknown cost gets the same treatment. Unknown evidence required for eligibility blocks promotion regardless of midpoint utility.

Use the Pareto frontier for utility, evidence quality, review cost and breadth before applying a chosen profile. Keep dominated entries discoverable. Rank eligible entries deterministically by profile utility, then evidence quality, then stable opportunity ID. At content-batch selection, use `0.85 × U + 0.15 × G`, where G is marginal coverage of the batch's explicitly declared unmet pair/variety/domain/family/modality targets, recalculated after each selection. Publish the target list and each marginal contribution. Coverage means reviewed relations and verified teaching scope, never assumed transfer from a multilingual label. Near-duplicate senses/families are clustered and contribute no repeated coverage benefit.

For research capacity, initially reserve 20% of review slots for undercovered pairs and disagreement/information-gain cases, 80% for the highest expected usable value; rotate empty strata explicitly. These are adjustable scheduling defaults. Do not let evidence abundance erase low-resource languages, and do not manufacture production quotas when qualified reviewers are absent. No click, streak, raw corpus size, market size, popularity or hidden LLM score enters linguistic value.

### Hypothetical scoring example

These invented vectors only demonstrate policy behavior; they are not scores assigned to real languages or Cards.

| Candidate | F,H,I,C,T,L,A,X,R,K | Teaching | Assessment | Translation |
| --- | --- | ---: | ---: | ---: |
| Everyday spelling trap | 90,90,40,40,60,35,85,95,90,20 | 65.50 | 70.75 | 73.75 |
| Context-rich concept phrase | 45,40,90,95,70,40,65,80,65,60 | 63.25 | 61.75 | 64.25 |
| Useful sound-alike cluster | 75,80,55,60,65,90,75,90,50,70 | 67.50 | 68.25 | 71.00 |

A concept phrase can be valuable despite lower encounter frequency. The sound cluster cannot enter a listening lesson if its audio gate fails, whatever its numerical rank. Weight-sensitivity tests (±20%, renormalized) must show rank changes and ties; publish uncertain rank bands rather than false precision.

## Operational ranking, clustering and visual Card grammar

This section is the working v1 bridge from the broad 8.1-million-row discovery
pool to reviewable clusters, Cards, collections and private experience. It does
not turn the discovery queue into linguistic confidence. The current queue
priority remains a cheap retrieval heuristic until the features below are
materialized and evaluated.

### One graph, five object types

1. A **form observation** is one source-backed language/variety, written form,
   pronunciation variant and sense bundle. It keeps the exact source revision.
2. A **surface cluster** relates observations through a named channel and
   normalizer version: exact spelling, accent-folded spelling, exact IPA or a
   bounded phonetic-distance rule. Exact signatures are equivalence groups;
   near-pronunciation edges are not transitive.
3. A **meaning node** is a reviewed, scoped sense/context proposition. It is
   never identified only by an English gloss.
4. A **contrast edge** is directed and context-bound. It records overlap
   topology, difference vector, misunderstanding risk, evidence and review.
5. A **Card** selects a teachable subgraph and rubric. A **collection** relates
   Cards without changing their identity. Private learner evidence is an
   overlay keyed by Card/revision, relation, assessed language and item version.

The supported overlap topologies are `equivalent`, `near_equivalent`,
`partial_overlap`, `containment`, `disjoint_homonymy`, `oppositional`,
`contextual_collision` and `unresolved`. A useful false friend normally needs
at least two supported meaning components and one contrast edge; sharing a
surface signature alone is only a lead.

### How different are the meanings?

Reviewers score a difference vector from 0–4, with null for unknown:

| Axis | Question |
| --- | --- |
| Denotation | Are the entities, events or truth conditions different? |
| Frame and roles | Do participants, agency, time or causality change? |
| Pragmatic force | Does the utterance imply or accomplish something different? |
| Social/register | Do relationship, politeness, region, taboo or formality differ? |
| Affect | Do valence, intensity, anticipation or ambivalence differ? |
| Cultural presupposition | Is background practice needed for the intended reading? |
| Distribution | Do collocation, construction or ordinary usage contexts diverge? |

The display must show the vector and topology. A scalar `D` is allowed only
when the seven axes have reviewed values under a named policy:

`D = 100 × weighted_mean(axis / 4)`.

The default policy weights the first four axes twice and the final three once.
`D` describes semantic distance; it is not priority. A rare pair can be very
different and still be a poor first Card. Misunderstanding likelihood and
consequence remain separate inputs to `H` in the editorial utility profile.
Unknown axes produce a score interval, never a midpoint presented as fact.

### How many languages and meanings are in the family?

Every cluster reports the raw breadth vector instead of a single inflated
language count:

- `L`: distinct reviewed language/variety nodes sharing the declared surface
  relation; modern, historical, reconstructed and constructed counts remain
  separate;
- `M`: distinct reviewed meaning components;
- `E`: supported directed contrast edges;
- `C`: edge coverage, `E / (L × (L − 1))`, when `L > 1`.

“False friend in N languages” is permitted only when all N observations share
the declared surface rule and the reviewed meaning graph contains at least two
components. Otherwise the truthful label is “surface candidate across N source
language labels.” For sorting, breadth uses diminishing returns so giant sparse
clusters do not bury a strong two-language lesson:

`B = 100 × min(1, ln(1 + L_reviewed) / ln(13))`.

The raw `L/M/E/C` values always accompany `B`. Batch selection uses marginal
coverage, so the fifth nearly identical Romance-language Card does not receive
the same collection benefit as the first supported non-English bridge.

### A working research sort for the current pool

Until reviewed vectors exist, the discovery queue may calculate an explicitly
labelled `research_priority_v1`, never a probability:

- `S` surface salience: 100 exact spelling, 90 exact IPA, 78 accent-folded
  spelling, 60 one-codepoint IPA; add five points for each additional observed
  channel, capped at 100;
- `D_hat` divergence proxy: low gloss overlap 70 with interval [20,100],
  unresolved overlap 50 with [0,100], shared gloss evidence 25 with [0,85];
- `B_hat` observed surface-cluster breadth using the log rule above, with
  reviewed breadth explicitly false;
- `G` marginal coverage of the named batch targets: language pair, family,
  modality, domain and script;
- `E_f` evidence feasibility: usable senses, pronunciation, source rights and
  likely reviewer coverage;
- `N` information gain: disagreement, an under-sampled stratum or a useful
  negative/control case.

`P_research = .25S + .25D_hat + .15B_hat + .15G + .10E_f + .10N`.

Every component carries a value/range, method, source revision and missingness.
Apply explicit penalties for excluded proper names, unattested generated forms,
source conflicts and unsupported variety collapse; a gate failure routes to
repair rather than merely lowering the score. Schedule 80% of review capacity
from the highest usable interval and 20% from under-covered/high-information
strata. The reviewed editorial queue continues to use the `F/H/I/C/T/L/A/X/R/K`
profiles above, and the private learner queue continues to use due obligations
and demonstrated needs. The three scores must never overwrite one another.

### Sorting, relating and merging rules

- **Deduplicate automatically** only when source identity, language/variety,
  exact form/pronunciation, sense locator, surface policy and source revision
  are the same. Preserve all contributing source pointers.
- **Relate by default.** Use `same_surface_as`, `sounds_like`, `partial_friend_of`,
  `false_friend_of`, `sense_contains`, `contrasts_with`, `translation_option_for`,
  `member_of_cluster`, `member_of_collection` and `prerequisite_for` edges.
- **Do not close triangles.** A sounds-like B and B sounds-like C does not prove
  A sounds like C. A contrasts with B and B with C does not establish A–C.
- **Merge Card content** only when the teaching proposition, scope, meaning
  partition, assessment rubric and rights are compatible. Append a merge event,
  retain every old Card ID as a resolvable alias, and preserve dissent.
- **Fork or split** when a relation needs a different learner outcome, domain,
  variety, evidence authority or assessment. New evidence can revise a Card;
  a different pedagogical claim receives a new related identity.
- **Collections never own Cards.** A Card can simultaneously belong to a
  spelling-trap deck, a language-pair bridge, a domain deck and a learner path.
  Removing it from a collection does not rewrite Card history.

The initial collection types are surface-family, concept-family, language
bridge, risk/domain and learner journey. Collection ordering uses greedy
marginal gain: `0.70 × editorial utility + 0.20 × unmet coverage + 0.10 ×
novel contrast`, recalculated after each pick. Near-duplicate meaning families
receive no repeated coverage gain.

### Generative visual contract: same anchor, different worlds

Generative media may illustrate reviewed context scenes, but a deterministic
compositor owns every word, language label, IPA string, relationship, status,
source mark and progress indicator. The model never types instructional text
into an image and never decides a linguistic claim.

Each visual Card has five layers:

1. **Shared anchor:** the repeated written form or sound ribbon occupies the
   same position, scale and silhouette across variants.
2. **Context windows:** one scene per meaning node uses the same framing but
   depicts different participants, action and setting. Language/variety is a
   text label, never a national flag or stereotyped person.
3. **Contrast seam:** topology and the largest reviewed differences appear as
   labelled connectors; shared facets remain visibly bridged.
4. **Evidence plate:** candidate/reviewed/accepted state, uncertainty, sources,
   rights and unavailable media are deterministic UI.
5. **Private experience rail:** encountered, distinguished, applied, retained
   and teach-back are separate evidence counters. The rail is personal state,
   not part of the public Card image or shared revision.

The front asks the learner to predict from the shared anchor. The reveal shows
the context windows and contrast seam. The back contains the full sense graph,
counterexamples, alternatives, evidence and revision history. A cluster Card
uses a hub-and-spoke atlas with one spoke per verified language/meaning node;
it must remain legible when only two spokes have been reviewed.

The generation packet contains only reviewed scene briefs, prohibited
stereotypes/symbols, required objects/actions, composition template, aspect
ratio, seed, model/version and rights policy. Output retains prompt digest,
asset digest, generation lineage, alt-description draft and human visual-review
decision. Unsafe, misleading or text-corrupted generations are rejected without
changing the Card. Styling may vary by collection; semantic colors, geometry
and evidence/progress placement stay invariant.

Experience is evidence, not decoration. Each stage counter requires a distinct
item/version/epoch receipt; replaying the same easy prompt cannot increase it.
Evidence can reverse or expire when an item or Card revision is withdrawn.
Collection completion aggregates supported stages across distinct constructs
and languages, reports coverage and uncertainty, and never becomes a claim of
general fluency or cultural empathy.

## Benchmark and acceptance

Pre-register a 180-item research pilot: 60 nominated false-friend candidates, 60 expression-contrast candidates, and 60 matched negatives/confounders. Candidate quotas are nominations, not labels. Stratify by the six languages, script, modality, variety and resource coverage; publish empty cells. Assign concept/word families, source passages, inverse pairs and paraphrase variants to one split to prevent leakage. Use 60 development, 60 calibration and 60 held-out test items; keep annotators blind to detector scores and candidate origin where feasible. Two independently scoped bilingual reviewers adjudicate sampled items and disagreements; unresolved cases retain their own label and are not forced into negatives.

This pilot is deliberately too small to claim calibrated performance in all thirty directions. Existing development code requires at least 50 calibration items per pair; preserve that minimum and expand per stratum when uncertainty requires it. No global score is relabelled pair-calibrated. Report precision@K, recall on a separately sampled annotated universe, rejection reasons, review yield/hour, pair/method macro results, false-promotion rate, agreement and uncertainty. False-friend and residual labels require separate evaluators. For calibrated supported strata, report Brier score, calibration error/bins, confidence intervals and drift; otherwise retain uncalibrated state.

Initial engineering target: no provenance/rights/privacy bypass, no missing-edge→gap promotion, no related-sense or true-friend control automatically accepted, deterministic replay/ranking, and all outputs traceable. Statistical targets such as reviewed candidate precision@20 ≥0.80 are provisional pilot goals; require uncertainty reporting and do not force acceptance to meet them. The gold set must include partial overlap, true cognates, inflections, accents, tone/stress contrasts, proper names/song titles, ordinary phrases, grammatical realizations, sparse data and model hallucinations.

## Persistent Card and shared improvement design

Keep **stable Card identity** separate from content revision/digest and evidence version. Re-scoring does not create a new Card. New evidence revises a compatible Card; a genuinely different teaching proposition forks or creates a related Card. Preserve legacy aliases and explicit merge/supersession links. Candidate database rows are not automatically durable Cards.

At the explicit forge boundary, allocate a real per-Card origin Hypercore and append `card.created` with Card ID, core key, revision, record digest and provenance. If custody cannot be established, retain a labelled draft; do not fabricate a core key. Audit and upgrade legacy candidate Cards lazily. The July Desktop export is locked to C01–C10; a reviewed evolving catalog and migration is required before accepting newly forged Cards.

The Card's portable dossier contains identity/aliases, immutable origin events, current manifest, scoped forms/senses/contrasts, evidence pointers and permitted excerpts, target alternatives/residual vectors, lessons and assessment-item versions, declared capabilities, review/dissent, corrections/retractions, public discussions, dependency digests, rights, availability and exact subscriber acknowledgements. A small per-Card index is rebuilt from its feed. Bulk corpora and heavy media remain content-addressed external stores; the Card carries resolvable pointers and attribution. Its data store is its own logical custody/history boundary; it need not duplicate the entire corpus or allocate a separate SQLite process.

Contributors append proposals in their own attributed histories. The Card owner/authorized scoped reviewers accept revisions without erasing dissent. Consumers pin an exact revision or subscribe to reviewed updates; show stale/offline/missing-media state. Canon, teaching acceptance, origin custody and fleet acknowledgement are independent facts. Overwind receives exact Card/core/revision/digest events through the existing reviewed adapter and returns a verified binding. Replica possession is not write authority; competing heads stay visible.

Each learner has a private overlay keyed by Card ID, revision, lesson/item version and target language. Attempts, audio, confidence, weaknesses and identity never become shared Card content by default. Consented aggregate research can produce a new minimized, reviewed Card-linked outcome record with method, sample scope, uncertainty and withdrawal status. The current five-learner minimum alone does not prevent differencing attacks: add release accounting, suppression and repeated-query controls before broader shared analytics. Card quality can improve from reviewed corrections and measured lesson outcomes, not popularity. Invalidate derived guidance, assessment evidence or recommendations when their exact source/review dependency is withdrawn or materially revised, with explainable migration and replay.

## Teaching, empathy and language skill progression

Each lesson uses a situated scene → learner prediction → meaning/context contrast → alternatives and counterexample → new scenario → teach-back → delayed transfer. False-friend variants include written disambiguation and licensed audio-only recognition; expression variants compare several acceptable translations and explain what each preserves. Ask what another speaker could mean, which context changes the interpretation, and when to ask for clarification. Score demonstrated interpretation, not a person's moral worth or an entire culture's empathy. Preserve disagreement and avoid claims that a community cannot feel or think a concept it labels differently.

Introduce a private **Language Skill** record for each language/variety. Every assessment binds prompt language, response language, assessed language(s), modality, construct, domain, assistance/hints, observer/evaluator provenance, exact Card/item version and uncertainty. A multilingual Card gives language credit only for the specific demonstrated skill. Translation-direction competence and cross-language bridge skills are separate relations; do not award all languages from one English answer.

Retain separate dimensions: recognition, listening discrimination, production, semantic interpretation, pragmatic/cultural judgment, transfer, delayed retention and teach-back. Self-confidence is compared with outcomes for calibration; it does not inflate ability. Start with rubric-based criterion evidence. Introduce item-response/Bayesian estimates only after sufficient calibrated observations, item difficulty and differential-item-functioning checks; account for hints, repeat exposure, accessibility accommodations and correlated items. Browser speech recognition is not an accent-quality oracle.

Use evidence stages per demonstrated skill: **encountered → recognized → applied in a new context → retained after delay → transferred/teach-back**. A level requires held-out task evidence across the declared blueprint and uncertainty bound, not total XP. XP can remain a reversible, diminishing-return activity credit with one award per defined item/evidence epoch; separate learning, teaching and discovery ledgers. Replays, repeated easy prompts and withdrawn assessments cannot inflate levels. Existing historical credit is preserved with its original meaning and never retroactively becomes verified proficiency.

The first comparative screen compares the individual's own languages across matched constructs, reporting coverage and uncertainty. A twelve-Card deck supports a narrow meaning/contrast skill profile, not general fluency or a CEFR certificate. Compare languages only where task difficulty/constructs have been equated; otherwise show separate portfolios and `insufficient_comparability`. Optional opt-in peer percentiles require representative cohorts, defined reference population, fairness analysis and privacy thresholds. No default public leaderboard.

## Translation augmentation

Expose a proposed shared-core `translation-guidance preview` contract (not an existing route): input text/span, source and target languages/varieties, context/domain/register, requested fidelity, and allowed Card revision set. Perform span/MWE detection, contextual sense selection, scoped Card retrieval and reranking. Return original text, suggested alternatives, concise gloss or optional cultural note, preserved/lost facets, uncertainty/abstention, and exact Card/revision/evidence references. Ambiguous input asks for context or returns alternatives; it does not force substitution.

Start with an explainable overlay. Preserve the unassisted baseline. A later translation system can consume the same structured constraints, detect conflicts between Cards, and record accepted edits as private events. Translation inputs remain private by default and never become Card corpus automatically. Live lookup validates current acceptance/retraction/revision; cached offline guidance exposes its bounded staleness. No current integration with Hapa Air Translate is assumed: verify its current API/custody contract before adding a consuming adapter.

Evaluate blinded held-out contextual translations with and without Card guidance: meaning adequacy, register/pragmatics, cultural explanation, omissions/additions, over-explanation, naturalness, false-trigger rate, abstention, latency and user acceptance. BLEU/string match or a single LLM judge cannot establish cultural adequacy. Use qualified reviewers and supported alternative translations; [culture-aware MT research](https://aclanthology.org/2026.acl-long.1367/) is an evaluation reference, not Hapa performance evidence. Release only scoped improvements; keep regressions, baseline and rollback.

## Incremental updates and execution order

Import source deltas into a staged snapshot; diff by source record identity and exact digest. Track added/changed/withdrawn senses, forms, pronunciations, examples, rights and reviews. Re-run only affected retrieval neighborhoods and reverse dependencies; retain a periodic full-rebuild parity check. Version evidence and score projections without changing Card IDs. Sense splits/merges append mappings; stale Card claims and cached translation guidance become review-required. Activation is atomic after validation, capacity and backup gates. Jobs have bounded batch size, checkpoints, cancel/resume and no unowned workers.

The following is the recommended **linear order**. Tasks can share existing modules, but advancing never hides an unmet prerequisite. WIP remains three globally and one per owner; the three existing infrastructure tasks are already in progress. Planning has not started new workers or overridden their owners.

| Step | Board task(s) | Output / completion gate |
| ---: | --- | --- |
| 1 | `hlang-real-lesson-slice-contract` | Reconcile Desktop/development baselines; freeze two Card questions, scopes, corpus receipts, reviewer needs, cost/time limits and no-Card rules |
| 2 | `hlang-first-wave-contracts` | Versioned false-friend, residual, ranking and language-assessment contracts; migration/identity decisions |
| 3 | `hlang-real-lesson-slice-custody` | Bounded independent lexical and usage packs with exact source rights/lineage; no full-corpus prerequisite |
| 4 | `hlang-first-wave-pronunciation` | Scoped attested readings/IPA/audio coverage, inferred fallback labels and listening gate |
| 5 | `hlang-real-lesson-slice-evidence-graph` | Slice form/sense/context graph, artifact filtering and direct relations using reconciled modules |
| 6 | `hlang-first-wave-false-friends` | Written OR sound retrieval, partial overlap and context classification with negative controls |
| 7 | `hlang-first-wave-expression-residuals` | Target alternative search, six-axis residual review packets and explicit resource gaps |
| 8 | `hlang-first-wave-benchmark` | Blinded family-split pilot labels, reviewer agreement and calibration eligibility report |
| 9 | `hlang-first-wave-rank-policy` | Versioned vector/profile policy, unknown handling, reproducible worked examples and sensitivity audit |
| 10 | `hlang-first-wave-ranking-lab` | Deterministic queues, marginal coverage, explanations and UI/API/CLI parity |
| 11 | `hlang-first-wave-incremental-deltas` | Change/retraction invalidation, bounded recomputation, resumable jobs and full-rebuild parity |
| 12 | `hlang-real-lesson-slice-bilingual-review` | Scoped claim decisions for the first two Cards, counterevidence, unresolved branches or no-Card decisions |
| 13 | `hlang-first-wave-card-custody` | Per-Card origin creation, evolving catalog, legacy mapping, portable dossier and two-replica/recovery proof |
| 14 | `hlang-real-lesson-card-forge` | Two reviewed lesson drafts with stable identity, mechanisms, alternatives, observable success and source closure |
| 15 | `hlang-real-lesson-product-parity` | Accessible complete lesson flows; truthful missing-audio state; shared service parity |
| 16 | `hlang-real-lesson-pedagogy-evaluation` | Immediate/novel/delayed evidence; scoped teaching decision and uncertainty; no automatic efficacy claim |
| 17 | `hlang-authentic-reviewed-card-overwind-gate` then `hlang-real-lesson-slice-closeout` | Reuse existing exact acknowledgement route and close the two-Card method proof before deck expansion |
| 18 | `hlang-first-wave-twelve-card-deck` | Expand reviewed pilot to target six/six deck with coverage and shortfall report |
| 19 | `hlang-first-wave-language-assessment` | Private assessment attribution to actual language, construct and item version; test anti-double-credit |
| 20 | `hlang-first-wave-skill-leveling` | Evidence stages, reversible credit, comparability tests, retention and honest per-language portfolio |
| 21 | `hlang-first-wave-translation-preview` | Scoped guidance preview and verified consuming adapter contract with baseline preserved |
| 22 | `hlang-first-wave-translation-evaluation` | Blinded comparative evaluation, false-trigger/abstention tests and scoped release decision |
| 23 | `hlang-first-wave-shared-improvement` | Consented minimized improvements, anti-differencing controls, review/revision/withdrawal propagation |
| 24 | `hlang-first-wave-release` | Twelve-Card release evidence, backup/restore, docs/retrieval/board writeback and next-scale decision |

Steps 2–13 extend the bounded M8.5 slice; steps 18–24 are M10 first-wave product work. Existing M7/M8 full-data and M9 production tasks stay in force and receive references to this contract. Do not mark full-corpus science tasks Done from a small pilot. A blocked reviewer/source step yields an actionable evidence debt, not invented community approval. Relative estimates belong to board tasks; no calendar commitment is implied until reviewer capacity and source coverage are measured.

The authentic one-Card Overwind gate now depends on the bounded reviewed forge,
pedagogy evaluation and existing Card-plane/review contracts. Its original
human authority, rights, exact receipt and failure requirements are preserved.
The full production adapter still depends on the full-corpus draft generator;
the two-Card method proof does not close that broader work.

## Maintenance and integration ownership

Hapa Language owns native language content, discovery and private learner state. Anvil validates; Overwind acknowledges shared Card history; Lore/Consul can carry scoped disputes and review provenance; Media/OmniVoice can supply permitted media; Lance can host evaluation projections; Skills/Character Sheets consume consented skill summaries; Hapa Air Translate can consume scoped guidance after interface verification. Wiki and Second Brain own explanatory/retrieval projections. No integration can confer linguistic authority by transport alone.

For every completed execution step, append exact source commits, input/policy versions, evidence class, failure/uncertainty and downstream invalidation to its board task. Update this plan when methods or thresholds change, regenerate the app documentation manifest/package inventory, update the Wiki page, and use the owned Second Brain CLI/API to refresh or record a typed deferred writeback. Preserve canonical source links and keep learner records/raw corpora out of these documentation surfaces.

Machine task packet: [first-language-cards-tasking.json](first-language-cards-tasking.json). It records proposed work and exact dependencies; board events own current task status. This plan creates no teaching acceptance, skill certification, new data acquisition, publication, or runtime feature by itself.
