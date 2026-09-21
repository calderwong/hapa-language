# Hapa connectivity

Status: verified local core with optional integrations

Reviewed: 2026-09-20

Runtime owner: `hapa-language-node`

Hapa Language is useful as a local application without another Hapa process.
Connectivity never upgrades candidate content, learner observations, a
signature, or a replica transfer into cultural or pedagogical truth.

## Connection matrix

| From → to | Transport and authority | Record owner | Consumer | Current status | Failure truth |
| --- | --- | --- | --- | --- | --- |
| Browser UI → application core | same-origin HTTP; automatic empty-body session create/resume; HTTP-only cookie and page-memory CSRF | Hapa Language core | local learner or curator | `verified` | invalid first-party metadata, unauthorized, offline, loading, stale, partial, conflicted, and retry states are visible |
| JSON CLI → application core | in-process Python adapter; deterministic JSON | Hapa Language core | operator or agent | `verified` | non-zero exit with machine-readable error |
| Loopback API → application core | literal-loopback HTTP; public health; bearer or same-origin session for protected routes | Hapa Language core | browser, operator, or local agent | `verified` | non-loopback bind and invalid authority fail closed |
| Documentation reader → packaged docs/schemas | allowlisted same-origin reads plus SHA-256 manifest verification | installed Hapa Language package | human or agent | `verified` | missing, changed, traversal, and unlisted assets fail closed |
| Core → private SQLite | local transaction and append-only private event ledger | local operator through Hapa Language | learning projections | `verified` | unavailable storage degrades readiness; private rows never become public by changing a flag |
| Core → public SQLite outbox | signed event plus durable local intent | Hapa Language origin | optional publication runtime | `verified` local queue | intent is `local_unacknowledged`, never peer custody |
| Core → Node sidecar | local JSON subprocess; pinned protocol and dependencies | Hapa Language origin identity/feed storage | Hypercore coordinator | `verified_bounded` | missing runtime/script/dependencies is `unavailable`; protocol or version mismatch is `degraded` |
| Sidecar → selected Hypercore peers | literal-loopback Noise/Hypercore selection and sparse transfer | each origin owns its feed; replicas remain observations | explicitly selected peers | `verified_bounded` local two-peer engineering scope | partial blocks/media/ancestry stay partial; pull never acknowledges local publication |
| Operator-provided bytes → peer-snapshot recovery | isolated snapshot store and deterministic CAS workflow | local recovery store | recovery workbench | `verified` | remote ingestion is unavailable; invalid bytes are unverified or quarantined and never reach learner/public ledgers |
| Hapa Language → Overwind | deterministic offline event package plus separately imported exact receipt; no live transport client | Hapa Language retains native authoring and local outbox custody | operator-mediated Card-plane handoff | `offline_export_and_strict_operator_attested_receipt_import` | staging/download never claim delivery; imported shape/bindings are verified, but producer identity and actual Postgres durability are not cryptographically verified |
| Hapa Language → Anvil | local required-path evaluator over the reviewed contract; no endpoint call | Hapa Language retains Card custody | validation-only report embedded in export | `offline_validation_only` | `forge`, `apply`, and `live_call` are false; absence cannot block authoring or promote a candidate |
| Hapa Language → front door/telemetry | reviewed source manifest and flow registration; no app-owned mutation of derived runtime health | front door and telemetry own their derived inventories | ecosystem discovery | `registered_static_inventory` | local app remains usable; maps must not turn static registration into live health |
| Hapa Language → Wiki/Second Brain | reviewed, sanitized writeback performed by separate authorized flows | Wiki owns canon; Second Brain owns retrieval/lineage records | humans and agents | `derived_not_runtime_dependency` | stale retrieval cannot override source, live endpoints, or board evidence |

## Runtime and custody are independent

| Evidence | Local application | Peer runtime | Publication custody |
| --- | --- | --- | --- |
| Sidecar or Node dependencies absent | ready for Cards, lessons, practice, governance, backup, and recovery | `unavailable` | unchanged; a queued intent remains `local_unacknowledged` |
| Sidecar protocol/dependency mismatch | locally ready | `degraded` | unchanged |
| Runtime healthy, no intent | locally ready | `available` | `idle` or local-only |
| Signed SQLite intent exists | locally ready | available, degraded, or unavailable independently | `local_unacknowledged`; queue remains available |
| Exact origin feed/block/event/digest receipt is stored | locally ready | current runtime may still later be unavailable | `acknowledged` historical origin fact |
| Sparse replica transfer has gaps | locally ready | `partial` | origin acknowledgement unchanged |
| No Card-plane spool exists | locally ready; status/export/dry-run write nothing | Hypercore fact unchanged | `local_unacknowledged`; deterministic preview only |
| Card-plane events staged locally | locally ready | Hypercore fact unchanged | `local_unacknowledged`; no Overwind delivery attempted |
| Exact operator-attested result declaring durable Overwind/Postgres acceptance imported for every current revision | locally ready | Hypercore fact unchanged | Card-plane outer truth is `acknowledged`; receipt producer/durability authenticity remains unverified offline |

The Card-plane spool is an origin outbox, not an Overwind cache. `local_stale`
means committed origin content changed after staging; it does not describe a
subscriber cache. Hapa Language has no Overwind read cache and makes no
stale-subscriber claim. See [CARD_PLANE.md](CARD_PLANE.md).

## Discovery and scale boundary

The manifest identifies the node, port, launch commands, capabilities, docs,
and declared exceptions. The front door and registry own resolved local paths
and launch inventory; the repository uses `.` instead of embedding one
workstation path. Internet discovery, NAT traversal, hostile-peer resistance,
and production network scale are not claimed.

## Current data-to-lesson status

The [broad target discovery pass](BROAD_TARGET_DISCOVERY.md) adds a separate
Kaikki/Wiktextract lexical and IPA research index with read-only UI/API/CLI
browsing and bulk CSV output. It does not activate the existing corpus, forge
Cards, claim reviewed false friends, or complete the older infrastructure
repairs. Calder's 2026-09-20 priority is breadth of targets before more lesson
engineering. Source-linked leads may later feed the reviewed Card route below.

The [two-pilot review edition](FIRST_LANGUAGE_CARDS_REVIEW.md) now exposes
source-linked editorial lesson drafts through `/review-edition`, authenticated
`GET /v1/review-edition` and the `review-edition` CLI command. It has no forge,
source acquisition, publication or learner-ledger side effects. These drafts
do not enter the existing Card catalog or count as reviewed teaching Cards.

The application and the language-data program are at different maturity
levels. Prototype 0.1 is a verified local application with ten candidate Cards,
the lesson/practice/review surfaces, and an offline Card-plane boundary. The
real-language data program has a large staged topic graph, but no machine
result is thereby a lexical equivalence, a language gap, an accepted lesson, or
evidence of learning effectiveness.

The current staged WikiDict refresh evidence records a 5,787,709,440-byte
SQLite graph with 14,189,722 canonical pages, 16,621,336 redirect aliases,
14,742,118 directed topic edges, 3,982,599 quarantined rows, all 30 directed
pairs, and 156,846 observations in each Vietnamese/Korean direction. It is
queryable in the audited builder but is not the activated application corpus.
The frozen legacy import remains a lossless bootstrap and regression source;
its rows are not teaching claims.

The board's full-corpus route still has three active infrastructure repairs and
many dependency-blocked scientific/pedagogical stages. In particular, lexical
sense evidence, usage evidence, concept alignment, artifact filtering,
realization classification, blinded bilingual evaluation, confidence
calibration, ranking, review, Card drafting, authentic teaching approval, and
an acknowledged Overwind round trip are not a completed production chain.

## Incremental evidence-to-Lesson Card contract

The initial content priorities, source-gap audit, false-friend and expression
contrast methods, ranking vectors, persistent Card custody, Language Skills,
translation preview, and ordered tasking are specified in
[First Language Cards](FIRST_LANGUAGE_CARDS_PLAN.md). This is a proposed
implementation plan; current runtime capability claims below remain bounded.

Large-corpus completeness must not prevent a small, honest end-to-end proof.
Every real-language lesson slice follows the same gates:

1. Select one bounded directional language pair, one meaning distinction, one
   domain/variety, and a stop condition. English is not a required pivot.
2. Lock immutable lexical, usage, context, rights, and source metadata for only
   that slice. Missing evidence stays missing.
3. Normalize forms, senses, constructions, contexts, and counterevidence while
   retaining exact source lineage and language-aware text handling.
4. Classify the observation as a resource gap, mapping artifact, expression
   opportunity, or no opportunity. A pipeline is allowed to produce no Card.
5. Have appropriately scoped bilingual/community reviewers inspect both the
   positive evidence and counterevidence. Record dissent and adjudication.
6. Generate a deterministic `card-candidate-brief`, then a lesson Card whose
   scenes, contrasts, prompts, assessment, variants, accessibility, and known
   limits are traceable to reviewed evidence.
7. Exercise the same Card through UI, API, and CLI; keep learner evidence in
   the private plane; evaluate usability, transfer, and delayed recall without
   overstating effectiveness.
8. Only after explicit review may the origin append a Card revision and stage
   it for Anvil validation and Overwind acknowledgement. Delivery, validation,
   review, canon, and teaching acceptance remain different facts.
9. Record the result—including a justified no-Card result—in Overwatch, update
   repository and Wiki documentation, and refresh Second Brain projections.

This slice route reuses the production contracts and algorithms. It does not
waive their guardrails or manufacture a production claim from a fixture.

## Hapa stack integration opportunities

| Surface | Useful integration | Authority and present boundary |
| --- | --- | --- |
| Hapa front door / Node Space | Discovery, launch, health, capability and degraded-state routing | Registry/probe projection only; it must not auto-launch or convert static registration into live health |
| Worldbuilding Wiki / Wiki Viewer | Canonical human explanation, flow diagrams, integration map and maintenance contract | Documentation truth, never learner/runtime truth |
| Second Brain | Sanitized retrieval for node, capabilities, evidence-to-lesson flow, board and next actions | No raw corpus bytes, learner attempts, recordings, private review identities or secrets; stale retrieval cannot override sources |
| Overwatch / Quest Keeper | Append-only tasks, blockers, evidence, decisions and dependency optimization | Coordination memory, not linguistic or pedagogical authority |
| Hapa Anvil | Schema, provenance, rights and policy validation of a candidate Card package | Validation-only until separately authorized; no custody or automatic promotion |
| Universal Card Plane / Overwind | Acknowledged immutable Card revisions, relationships, dissent, supersession and retraction | Only reviewed Card events cross; Postgres is acknowledged subscriber truth, Redis/Elasticsearch are rebuildable projections |
| Hapa Lore / Consul | Scoped cultural context, claims, dissent, reviewer roles and governance decisions | Source- and scope-bound interpretation; no whole-language authority inferred from one reviewer |
| Catalog | Discovery/distribution of reviewed decks and declared licenses | Optional downstream catalog projection; never evidence, review or learner-state authority |
| Lance | Bounded benchmark, evaluation and aggregate reporting projections | Derived analytics only; pair/variety coverage and uncertainty must remain visible |
| Media Hub / OmniVoice | Rights-cleared pronunciation, prosody, gesture and scene media jobs | Media provenance and consent remain attached; generated media inherits candidate status |
| Avatar / Agent Registry / Skills | Route curator, linguist, educator, red-team and accessibility roles | Identity and capability routing does not confer review authority without a scoped grant |
| Telemetry / Maintenance Console | Service health, job progress, freshness and documentation drift | Operational metadata only; never raw learner or linguistic-content telemetry |

Priority order is: (1) bounded real-language slice, (2) reviewed Lesson Card,
(3) exact Card custody/Overwind acknowledgement, then (4) optional discovery,
analytics, media, catalog, and agent-routing projections.

## Documentation continuity protocol

Any change to a capability, schema, source cohort, truth label, integration,
port/auth surface, privacy boundary, board milestone, or release status must be
closed with the following documentation transaction:

1. Update the owning repository contract and evidence first. Regenerate the
   closed documentation manifest when a packaged document changes.
2. Update the Wiki node page and the affected capability or flow page. State
   whether the claim is verified, staged, candidate, blocked, or proposed.
3. Refresh Second Brain only through its owned CLI/API and verify retrieval by
   the stable handles `hapa-language-node`, `hapa-app-hapa-language`,
   `Hapa Language evidence to Lesson Card`, and `Hapa Language integration`.
4. Append a linked Overwatch comment or task event with the source commit,
   evidence digest, limitations, and remaining dependency. Never rewrite board
   history.
5. Check repository/Wiki links and run the smallest relevant documentation,
   API, CLI and UI parity tests. A documentation sync is not complete merely
   because files were edited.

If one receiving surface is unavailable, record a typed deferred writeback on
the board and leave the newer source-owned statement authoritative. Never copy
private learner data, raw credentials, raw source corpora, unredacted local
paths from public packets, or unsupported teaching/canon claims into the Wiki
or Second Brain.
