# Hapa Language agent contract

Before changing this repository, read:

1. `/Users/calderwong/Desktop/hapa/docs/HAPA_PROTOCOL_STANDARDS.md`
2. `docs/PRODUCT_REQUIREMENTS.md`
3. `docs/ARCHITECTURE.md`
4. `docs/THREAT_AND_ASSUMPTION_REGISTER.md`
5. the relevant card on Overwatch board `hapa-app-hapa-language`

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

## Definition of done

A capability is done only when its core transition works through all promised surfaces, denial/error states are tested, documentation names the custody and limitations, and the board contains linked evidence.
