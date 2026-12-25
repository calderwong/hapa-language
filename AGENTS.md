# Hapa Language agent contract

<!-- HAPA_ECOSYSTEM_AGENT_CONTEXT_START -->
## Ecosystem stage and claim discipline

- Treat this repository's Hapa-facing work as **First Pass / Prototype Stage** unless the owning docs explicitly declare a narrower, evidence-backed maturity for the capability in scope. Never imply a general stability, compatibility, availability, support, or production-readiness guarantee.
- `Core` means important to current ecosystem operation, not production-ready. Preserve explicit local states such as released, verified, MVP, scaffold, deprecated, or archive/reference, and keep each claim bounded to its evidence.
- Use Hapa as an artist kit: apps/nodes are work surfaces or specialized paints, Cards/Decks are reusable swatches and recipes, agents are paintbrushes, and protocols keep the canvas attributable and reversible. Begin from the nearest existing app, Card, agent pattern, or protocol as a jump-off point; inspect it, adapt it, verify it, and write useful evidence back.
- Preserve origin ownership, custody, authority, privacy, licenses, upstream attribution, and lineage. Hapa presence or integration never transfers upstream ownership.
- The open invite to for-profit and nonprofit teams is exploratory. Do not imply partnership, endorsement, acceptance, compatibility, decentralization, funding, nonprofit status, commerce capability, or commercial terms without separate evidence and explicit human approval.
- Canonical guidance: `$HAPA_FRONT_DOOR_ROOT/docs/ECOSYSTEM_STAGE_AND_PARTICIPATION.md` ([public copy](https://github.com/calderwong/hapa/blob/main/docs/ECOSYSTEM_STAGE_AND_PARTICIPATION.md)).
<!-- HAPA_ECOSYSTEM_AGENT_CONTEXT_END -->

Before changing this repository, read:

1. `/Users/calderwong/Desktop/hapa/docs/HAPA_PROTOCOL_STANDARDS.md`
2. `docs/PRODUCT_REQUIREMENTS.md`
3. `docs/ARCHITECTURE.md`
4. `docs/THREAT_AND_ASSUMPTION_REGISTER.md`
5. the relevant card on Overwatch board `hapa-app-hapa-language`
6. `docs/HAPA_CONNECTIVITY.md` for the evidence-to-Lesson Card, integration,
   and documentation-continuity contracts

## Invariants

- Integrity > Flow > Form > Decoration.
- One application core serves UI, API, and JSON CLI.
- A Card is a versioned pedagogical manifest over independently addressable graph objects.
- Public objects have stable global IDs, provenance, scope, license, evidence, version, ancestry, and truth state.
- Candidate content cannot self-promote to community-attested, expert-reviewed, or accepted-for-teaching.
- Private learner events, raw attempts, transcripts, recordings, hesitation, mastery, and notes never enter public feeds or exports by default.
- Public shared history becomes authoritative only after a verifiable Hypercore acknowledgement; SQLite pending intent is `local-unacknowledged`.
- Append-only history is never rewritten. Corrections append revisions, challenges, retractions, tombstones, or redacted custody facts.
- Browser mutations require same-origin session plus CSRF; API clients require bearer authority. Secrets never enter URLs, Git, static assets, health, logs, or public provenance.
- Every shipped state has a truthful UI: empty, loading, unavailable, unauthorized, offline, stale, partial, conflicted, retrying, quarantined, or acknowledged.
- Evidence-derived Card quality, mastery, and credits must link to inspectable events; no decorative XP, tiers, or rarity.

## Workflow

- Keep Overwatch history append-only and comment evidence before closing a card.
- Respect dependency gates and global/per-owner WIP limits.
- Use small deterministic fixtures; never claim they validate real pedagogy or community truth.
- Add or update tests with each invariant-changing implementation.
- Keep mutable runtime state under `HAPA_LANGUAGE_STATE_ROOT` or `~/.hapa-language`, outside Git.
- Do not write directly to external Hapa repositories until the board card authorizes the registration/writeback and the receiving surface is re-read.
- Close documentation-affecting changes as one transaction: update the owning
  app contract, regenerate its closed documentation manifest, update the Wiki
  node plus affected flow/capability page, refresh Second Brain through its
  owned CLI/API, verify stable retrieval handles, and append linked evidence to
  `hapa-app-hapa-language`. If a receiver is unavailable, append a typed
  deferred-writeback event instead of implying synchronization.
- Never place private learner evidence, raw corpus bytes, credentials,
  recordings, private reviewer material, or unsupported teaching/canon claims
  in the Wiki, Second Brain, board, or public integration packets.

## Definition of done

A capability is done only when its core transition works through all promised surfaces, denial/error states are tested, documentation names the custody and limitations, and the board contains linked evidence.

## Code and documentation always sync — 2026-12-25

Push what you commit, at once. Code and documentation always sync to this repository's home on GitHub, public or private, and nobody asks Calder about it. Data that a running copy made follows `.hapa/sync.json`; without a rule it stays. Keys never go. Never force. The rule: [Code, documentation and data](https://github.com/calderwong/hapa/blob/main/docs/CODE_DOCS_AND_DATA.md).
