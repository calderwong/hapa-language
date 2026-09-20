# Hapa Second Brain writeback

Status: sanitized outbound packet implemented

Reviewed: 2026-09-20

Origin owner: `hapa-language-node`

Retrieval owner after approved import: `hapa-second-brain`

Board card: `hlang-second-brain-writeback`

## Purpose

Hapa Language publishes one small, reviewable packet so the completed product,
its board, its ecosystem paths, and its remaining work can be found from Hapa
Second Brain. The packet is an outbound summary, not a database replica and not
a runtime dependency.

The application owns the packet at
`outbox/second-brain/hapa-language-prototype-0.1.json`. Second Brain owns any
retrieval, attribution, telemetry, or index records created through its public
CLI/API. Hapa Language never writes Second Brain's SQLite database directly.

## Privacy closure

The packet contains:

- release review and evidence classes;
- product and ecosystem knowledge gained;
- explicit next actions and deferred work;
- repository, documentation, Wiki, front-door, and board paths;
- bounded Card-plane and content truth labels.

It contains no learner profile, onboarding choice, attempt, mastery score,
recommendation, voice sample, transcript, contribution draft, review identity,
session cookie or signing material, bearer token, CSRF value, private event,
or Card-plane receipt. The ten bundled Cards are identified only as candidate
fixtures; the packet does not promote them into teaching canon.

## Approved write path

Use Second Brain's own interface from its repository root:

```text
python3 second_brain.py refresh-ecosystem-map
python3 second_brain.py register-creation hapa-language-node --target-type hapa_node --actor-name Codex --relation released_sanitized_application_summary --summary "Hapa Language Prototype 0.1 release packet; candidate content and offline integration boundaries preserved."
python3 second_brain.py register-creation hapa-app-hapa-language --target-type kanban_board --actor-name Overwatch --relation canonical_delivery_board --summary "Canonical Hapa Language build board and release evidence index; read live closure state from Overwatch."
python3 second_brain.py register-node-telemetry hapa-language-node --target-type hapa_node --target-label "Hapa Language" --agent-name Codex --event-type creation --relation-type released_verified_local_prototype --source-system hapa-language --intensity 0.9
python3 second_brain.py register-node-telemetry hapa-app-hapa-language --target-type hapa_project --target-label "Hapa Language Overwatch Kanban" --agent-name Codex --event-type creation --relation-type canonical_delivery_board --source-system hapa-overwatch-kanban --intensity 0.9
python3 second_brain.py node-space --limit 400 --activity-limit 400
```

Those commands append owned attribution/telemetry records and refresh derived
ecosystem projections through the Second Brain application. They do not make
Second Brain the source of truth for native Cards, learner state, application
runtime, Git history, board events, or delivery receipts.

## Retrieval acceptance

The writeback is complete only when Second Brain's owned `node-space` graph
retrieves both exact keys as nodes, edges, and activity records:

- `hapa-language-node`
- `hapa-app-hapa-language`

Generic keyword search can return broader linguistic material and is not the
acceptance oracle for project handles. The evidence must distinguish a
successful local node-space lookup from live
Overwind delivery, public publication, or external production availability.

The current retrieval contract also requires these phrases to resolve to the
updated Wiki/app documentation after an ecosystem sync:

- `Hapa Language evidence to Lesson Card`
- `Hapa Language real-language vertical slice`
- `Hapa Language integration`
- `Hapa Language documentation continuity`

The indexed record should expose the current split truth: the application is a
verified local prototype; the staged six-language topic graph is substantial
but not activated lexical or pedagogical truth; and the real-evidence →
reviewed Lesson Card → acknowledged Card path remains incomplete.

## Maintenance transaction

When implementation, data custody, review status, integrations, or board state
changes, the owning agent must update repository documentation and the Wiki
first, run `sync-ecosystem --reason <bounded-reason>`, refresh the relevant
ecosystem/node-skill/capability projections, and verify the stable retrieval
handles. The final Overwatch evidence must name what changed, which source
commit or artifact owns the new truth, what remained private, and what is still
blocked. Direct writes to Second Brain SQLite are forbidden.

Second Brain should retain a sanitized summary and source links, not duplicate
the corpus, private learner ledger, raw attempt text, recordings, credentials,
reviewer-private material, or application outbox. If the projection becomes
stale, source repository and append-only board evidence win.

## Truth boundaries carried forward

- Bundled linguistic material: `candidate_not_accepted_for_teaching`.
- Anvil: local reversible validation only; no forge, apply, or custody transfer.
- Overwind: deterministic offline handoff only; no live transport in the app.
- Imported Card-plane receipt: strict operator attestation whose producer and
  actual Postgres durability are not cryptographically verified offline.
- Second Brain record: sanitized retrieval/lineage memory, not runtime or
  learner source truth.
