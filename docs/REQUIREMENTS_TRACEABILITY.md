# Requirements traceability

This matrix maps every coded source family into the canonical product contract, Overwatch execution cards, and proof. It does not claim that a fixture proves linguistic truth or pedagogy.

Board: `hapa-app-hapa-language`  
Primary source: `hapa-language-learning-reqs.rtf`

## Consolidated Requirements v2.0

| Source IDs | Canonical capability | Primary board work | Required proof |
| --- | --- | --- | --- |
| `FOUND-01..10` | Non-pivot plural meaning, conceptual transfer, residuals, scoped claims | `hlang-canonical-spec`, `hlang-meaning-graph-schema`, `hlang-claims-evidence` | Non-pivot fixtures, residual/conflict invariants |
| `CXN-01..10` | Fixed/partial/schematic constructions, typed/nested slots, dimensional fixedness, ranked pluggable parsing, heuristic humility, separate word/construction mastery | `hlang-meaning-graph-schema`, `hlang-card-manifest`, `hlang-seed-c05`, `hlang-seed-c06`, `hlang-test-suite` | Per-ID schema fixtures, alternative-ranking trace, parser-plugin fixture, and separate mastery assertions |
| `MULTI-01..12` | Multi-label gesture, signs-as-languages, time tiers, consent, raw/derived separation | `hlang-learning-privacy`, `hlang-artifact-store`, `hlang-gesture-timeline`, `hlang-seed-c08` | Timeline, no-video, consent, and type-separation tests |
| `LEARN-12..17` | Known-language misconceptions, form/concept errors, novel transfer, background-specific explanations | `hlang-transfer-trajectories`, `hlang-recommendation`, `hlang-learning-aggregate` | Trajectory and ranking traces; privacy audit |
| `DATA-01..09` | Stable native/external IDs, typed mappings, modification status, JSON-LD, provenance/license, media addressing, durable identity, extension/evolution | `hlang-stable-identity`, `hlang-jsonld`, `hlang-artifact-store`, `hlang-source-registry`, `hlang-test-suite` | Per-ID mapping taxonomy, identity, round-trip, unknown-extension, license, and migration fixtures |
| `P2P-01..12` | Local-first signed events, deterministic convergence, per-artifact merge, selective sync, conflicts, withdrawal, required indexes, privacy, integrity, partial availability | `hlang-event-ledger`, `hlang-peer-bundles`, `hlang-conflict-fork`, `hlang-hypercore-adapter`, `hlang-offline-recovery-ui`, `hlang-security-privacy-audit` | Tamper, two-peer reconstruction, sparse bundle, per-artifact merge, retraction/withdrawal, index, conflict, offline, resident workbench parity, publication crash recovery, and custody-state tests |

All 59 v2.0 coded requirements appear in the six source ranges above.

## Consolidated Requirements v0.2

| Source IDs | Canonical capability | Primary board work | Required proof |
| --- | --- | --- | --- |
| `CORE-001..008` | Concept-first/not-only, no pivot, residuals, hypotheses, claims, truth divergence, privacy, accountable value | `hlang-canonical-spec`, `hlang-meaning-graph-schema`, `hlang-claims-evidence`, `hlang-learning-privacy`, `hlang-practice-evidence` | Per-ID source trace plus non-pivot, conflict, consent/publication, and accountable-value tests |
| `MODEL-001..012` | Meaning field through Card presentation object | `hlang-stable-identity`, `hlang-meaning-graph-schema`, `hlang-card-manifest`, `hlang-source-registry` | Per-entity schema coverage matrix and independent-identity failures |
| `MEAN-001..010` | Parallel scene, contrast, construal, pragmatic, affective, embodied, expression, residual, NSM-optional representations | `hlang-meaning-graph-schema`, `hlang-jsonld`, `hlang-test-suite` | Per-layer fixtures and parallel-representation round trip |
| `CARD-001..009` | Nine Card formats | `hlang-card-manifest`, `hlang-ten-card-gate`, `hlang-library-graph` | One valid fixture per format, invalid fixtures, and Library filters |
| `LAYER-001..004` | Knowledge, pedagogy, private learner, aggregate research | `hlang-learning-privacy`, `hlang-local-store`, `hlang-learning-aggregate`, `hlang-security-privacy-audit` | Physical/logical partition and leak tests |
| `MULTI-001..005` | Independent tiers, overlapping dimensions, object distinctions, video-first, flexible timing | `hlang-artifact-store`, `hlang-gesture-timeline`, `hlang-test-suite` | Multimodal per-ID fixture, alignment/phase assertions, and no-invented-gesture test |
| `DISC-001..007` | Candidate-only multilingual discovery and human validation | `hlang-contribution-studio`, `hlang-review-workbench`, `hlang-source-registry`, M7–M9 data-foundation quest | Candidate cannot self-promote; source gap visible; corpus/opportunity contract rejects equivalence, absence, acceptance, and publication overclaim |
| `SYNC-001..008` | Hypercore source direction, event materialization, no LWW, bounded CRDT, no Locorda dependency, JSON-LD boundary, deferred DID, measured indexes | `hlang-event-ledger`, `hlang-local-store`, `hlang-peer-bundles`, `hlang-hypercore-adapter`, `hlang-jsonld`, `hlang-architecture-adrs` | Replay, two-peer selective replication, working adapter, CRDT boundary, and measured index audit |
| `GOV-001..006` | No global truth vote, scoped communities, curated views, domain reputation, dissent, teaching-vs-cultural separation | `hlang-claims-evidence`, `hlang-contribution-studio`, `hlang-review-workbench` | Competing claim, scoped reputation, dissent, and separation-of-duty tests |
| `LEARN-001..005` | Transfer, trajectories, bridge personalization, separate credits, impact value | `hlang-practice-evidence`, `hlang-transfer-trajectories`, `hlang-recommendation`, `hlang-learning-aggregate` | Trajectory, three-ledger credit, impact-value, and aggregate-to-later-lesson tests |
| `CUR-001..008` | Functional/compositional leverage, divergence, separate transfer/social risk, cultural-perspective gain, emotional/personal relevance, retention, bridge/evidence strength, interaction cost | `hlang-recommendation`, `hlang-test-suite` | Twelve-factor deterministic priority trace, fixed-obligation precedence, integer arithmetic, and no collapsed dimensions |

All 82 v0.2 coded requirements appear in the eleven source ranges above.

## v0.1 intent disposition

| Earlier family | Current disposition | Proof |
| --- | --- | --- |
| `HAP-001..005` | Carried forward: concept/perspective learning, empathy as an outcome hypothesis, cross-language graph, learning plus knowledge creation, open-knowledge ethos. No empathy-effect claim without study. | `hlang-canonical-spec`, `hlang-card-manifest`, `hlang-documentation-suite` |
| `CARD-001` | Superseded: a Card is a versioned pedagogical manifest over independently addressable graph objects, not one concept node. | `hlang-card-manifest`; independent-identity fixtures |
| `CARD-002..009` | Carried forward and expanded: short living multimodal lessons, layers, history, graph, peers, and accountable outcomes. | `hlang-card-manifest`, `hlang-event-ledger`, `hlang-practice-evidence` |
| `INT-001..007` | Carried forward with bounded truth: natural conversation/voice is optional rather than the only interface; private evidence, natural assessment, learner/teacher roles, portfolio, separate rewards, and shared knowledge remain. | `hlang-voice-pronunciation`, `hlang-learning-privacy`, `hlang-portfolio-review`, `hlang-practice-evidence` |
| `MEAN-001..004` | Adapted from a universal intermediate meaning into plural parallel representations and explicit residuals/uncertainty. | `hlang-meaning-graph-schema`, `hlang-jsonld` |
| `CUR-001..005` | Carried forward and expanded into the inspectable twelve-factor priority vector with review/misconception/evidence obligations ahead of growth. | `hlang-recommendation`, `hlang-test-suite` |
| `LOOP-001..005` | Carried forward: confusion/trajectory evidence, later-learner feedback, cultural-vs-pedagogical separation, and measured benchmark claims. | `hlang-transfer-trajectories`, `hlang-learning-aggregate`, `hlang-first-card-e2e` |
| `DISC-001..006` | Candidate discovery intent carried forward; large-scale ingestion/mining is now activated after the verified 0.1 loop under the stricter local corpus/opportunity boundary. | `hlang-data-contract` through `hlang-data-foundation-release-drain`; contribution/review governance remains authoritative |
| `MM-001..005` | Carried forward with consent/degraded boundaries: voice, visual concepts, scripts, gesture, and multilingual literary Cards. | `hlang-voice-pronunciation`, `hlang-gesture-timeline`, seed Cards and accessibility audit |

All 46 older coded requirements are covered by the nine family dispositions above.

## User and Hapa mandates added to the source contract

| Mandate | Board work | Proof |
| --- | --- | --- |
| Standalone Git repository before implementation | `hlang-git-gate` | Source-baseline commit and board evidence |
| Lovable Hapa-standard UI | `hlang-ui-shell`, `hlang-design-accessibility` | Dated Neoblade audit, screenshots, accessibility checks |
| Complete UI/API/CLI | `hlang-api-contract`, `hlang-json-cli`, all public feature cards | Shared golden fixtures and parity matrix |
| Well documented | `hlang-documentation-suite` | Docs index, links, command smokes |
| Hapa Cards/mechanics | `hlang-card-manifest`, `hlang-practice-evidence` | Evidence-derived affixes/quality/XP, receipts, success tests |
| Standard Kanban and board drain | `hlang-board-pass`, `hlang-board-drain` | Dependency health, comments, telemetry, final smoke |
| Ecosystem registration | manifest, Card Plane, front-door, Wiki/Flow, Second Brain cards | Registry/links/outbox and sanitized writeback proofs |
| Fully local multilingual data foundation and ranked Card opportunities | M7–M9 Cards from `hlang-data-contract` through `hlang-data-foundation-release-drain` | Pinned/current snapshots, restore proof, 30-direction evidence/calibration, transparent value trace, candidate-only Card receipts, UI/API/CLI parity |

## Evidence classes

- `verified_local_source`: a pinned file or digest was inspected.
- `verified_fixture`: deterministic code behavior against synthetic/public fixtures.
- `verified_runtime`: a real local process and surface were exercised.
- `human_review`: an identified human made a scoped Review Gate decision.
- `production_evidence`: observed behavior with declared deployment/sample boundaries.
- `inference`: a reasoned proposal not yet verified.
- `scaffold`: structure exists but the capability is not proven.

No automated test can upgrade a linguistic candidate to community-attested or accepted-for-teaching.
