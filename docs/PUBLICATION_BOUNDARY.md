# Publication boundary

Status: verified for the Prototype 0.1 origin transaction  
Reviewed: 2026-07-15  
Origin owner: `hapa-language-node`

Publication is a custody transition, not a synonym for save, sign, queue,
transfer, merge, validation, review, or display. Hapa Language keeps native
authoring custody and advances shared-origin truth only from exact receipts.

## Asset and record custody

| Asset or record | Location | Owner/source of record | Git or wheel | Publication rule |
| --- | --- | --- | --- | --- |
| Application source and original docs | repository | Hapa Language Git history | Git; redistributable files follow repository license | code/documentation release is not Card publication |
| Candidate Cards, Claims, graphs, source registry | `data/` package assets | Hapa Language origin | Git and wheel | candidate only; no teaching acceptance or community authority |
| UI, schemas, docs, sidecar source and lock | exact `package-assets.txt` members | Hapa Language release | wheel | immutable runtime inputs; sidecar presence is not peer availability |
| Platform-specific `sidecar/node_modules` | operator-controlled install | local operator | excluded | required for peer runtime; dependency presence grants no acknowledgement |
| Private learner events, attempts, mastery, hesitation, notes | private SQLite ledger | local learner/operator through Hapa Language | excluded | export `never`; cannot enter a public feed by changing a flag |
| Raw microphone audio | browser page memory | current browser session | excluded | never uploaded, stored, logged, backed up, or published |
| Contribution/review/trajectory private records | private SQLite ledger | Hapa Language local core | excluded | a separately minimized public object and explicit authority are required |
| Signed public event and pending outbox | public SQLite ledger | Hapa Language origin | excluded | `local_unacknowledged`; retryable intent is not peer custody |
| Acknowledged origin event | exact origin Hypercore feed receipt plus stored SQLite acknowledgement | acknowledged origin feed; SQLite is a local receipt/projection | excluded | only an exact feed/block/length/event/digest match advances to `acknowledged` |
| Pulled peer blocks and retained snapshots | replica/feed storage or isolated peer-snapshot store | observed peer origin; local copy is not new origin | excluded | transfer/verification never acknowledges local publication or establishes consensus |
| Backup bundle | owner-selected directory | local operator | excluded | plaintext private-data copy; explicit acknowledgement and offline restore discipline required |
| API token, bootstrap, cookie, CSRF, signing key | owner-only state or memory | local authority manager | excluded | never URL, static asset, manifest, log, health, provenance, or public payload |
| Runtime receipt and locks | `STATE_ROOT/runtime` | exact managed process | excluded | authority-free process identity; not publication evidence |
| Overwind ledger/cursor/acknowledgement | no Prototype 0.1 adapter | future Overwind subscriber | absent | `not_wired`; no Overwind truth or receipt is claimed |
| Anvil validation result | no Prototype 0.1 adapter | future validation-only evaluator; Hapa Language retains custody | absent | validation cannot publish, acknowledge, or promote a Card |

## Current origin transaction

1. The shared core validates a minimized, deterministic public object,
   provenance, privacy, identity, audience, and license policy.
2. Public SQLite stores a signed event and durable pending outbox intent. The
   capability reports queue availability independently of peer runtime.
3. Optional Hypercore push loads that exact stored event; callers cannot supply
   a replacement event or arbitrary receipt.
4. The origin sidecar appends once and returns the immutable feed, block,
   length, event ID, and digest receipt.
5. SQLite accepts only the exact matching receipt and then reports
   `acknowledged`. A crash or retry uses deterministic identity and cannot
   append a second cultural history.

`append` alone does not record publication acknowledgement. `select` and `pull`
produce replica-transfer evidence only. Runtime availability, a signature, a
network call, and a stored intent never substitute for the receipt.

## Private-to-public rule

A private learner record is never relabelled public. A public contribution must
be a new minimized derivative with explicit audience, license, identity mode,
scope, source/evidence references, and consent. Raw attempts, transcripts,
recordings, hesitation, mastery, notes, secrets, filesystem paths, and private
canaries are prohibited. Syntactic scanning cannot infer semantic privacy in
an allowed human-readable label, so human publication review remains required.

## Card-plane and validation boundary

Prototype 0.1 does not yet publish to Overwind. When an adapter is authorized,
Hapa Language must retain its durable monotonic origin outbox, wait for an
explicit Overwind acknowledgement before claiming subscriber replication, and
bind subscriber reads to ledger watermarks. Redis and Elasticsearch are
rebuildable serving projections; any local fallback must say `local-stale` with
age and bound.

Anvil may later validate schema, mechanics, provenance shape, or risk, but it is
validation-only and reversible. It cannot take native authoring custody, choose
cultural truth, accept a Card for teaching, or mutate live history.

## Corrections and deletion

Acknowledged append-only history is not rewritten. Correction, challenge,
supersession, retraction, tombstone, restoration, or redacted custody facts are
new events linked to their predecessors. Unpublished local drafts may follow
owner retention policy; acknowledged peer bytes may remain with earlier peers
after a retraction.

