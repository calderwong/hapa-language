# Hapa Second Brain writeback

Status: sanitized outbound packets staged; data-foundation milestone not applied

Reviewed: 2026-07-16

Origin owner: `hapa-language-node`

Retrieval owner after approved import: `hapa-second-brain`

Board cards: `hlang-second-brain-writeback`, `hlang-data-docs-ecosystem`

## Purpose

Hapa Language stages small, reviewable packets so the application, board,
ecosystem paths, verified milestones, and remaining work can be found from Hapa
Second Brain. A packet is an outbound summary, not a database replica or runtime
dependency.

The application owns two Second Brain packets and one Wiki draft:

| Artifact | Scope | State |
| --- | --- | --- |
| `outbox/second-brain/hapa-language-prototype-0.1.json` | Prototype 0.1 product summary | existing outbound packet |
| `outbox/second-brain/hapa-language-data-foundation-2026-07-16.json` | Data foundation and Opportunity Lab milestone | staged, not imported |
| `outbox/wiki/hapa-language-data-foundation-2026-07-16.md` | Sanitized Wiki projection of the milestone | staged, not copied |

Second Brain owns any retrieval, attribution, telemetry, or index records
created through its public CLI/API. The Hapa Wiki owns any canonical page made
from the draft. Hapa Language never writes either system's private storage
directly.

## Data-foundation milestone truth

The new packet carries these bounded claims:

- a real historical WikiDict corpus is held locally as 27 blobs,
  579,179,529 source bytes, and 18,882,228 physical rows;
- the historical topology supplies 20 of 30 directed resources, which is not
  lexical absence evidence;
- the current six-wiki QID/namespace-aware refresh is not yet acquired; the
  dated capacity failure is expired historical evidence, so no current
  snapshot or freshness claim exists;
- production opportunity readiness has 30 `resource_gap` directions and zero
  candidates;
- Card marking and forging are candidate-only, with no authoritative Card,
  teaching acceptance, or publication side effect; and
- the real historical v3 bundle was fully verified and restored offline in
  isolation; it is same-device custody, predates expanded application-state
  closure, and does not prove independent-device disaster recovery.

The UI, CLI, and API share the same local service core. The first-party browser
automatically creates a same-origin local session and does not require a person
to find and paste a bootstrap value on the same machine.

## Privacy closure

The packets contain:

- release and milestone review with explicit evidence classes;
- product and ecosystem knowledge gained;
- explicit next actions and deferred work;
- repository, documentation, Wiki, front-door, and board paths;
- bounded Card-plane, corpus, opportunity, refresh, and backup truth labels.

They contain no learner profile, onboarding choice, attempt, mastery score,
recommendation, voice sample, transcript, contribution draft, review identity,
private triage or decision content, session cookie or signing material, bearer
token, CSRF value, private event, raw linguistic evidence, or Card-plane
receipt. Any bundled or generated Card remains candidate-only; neither packet
promotes content into teaching canon.

## Staging boundary

The canonical Hapa Wiki and Hapa Second Brain were read-only for this work.
Therefore:

- neither new staged artifact was copied or imported;
- the implementation and evidence remain in the writable workspace repository;
  the separate Desktop application target was not updated by this packet;
- the Second Brain database, ecosystem map, node-space graph, and telemetry
  remain unchanged by this milestone packet; and
- the presence of an outbox file is not evidence of canonical application or
  retrieval acceptance.

Apply only after operator review through the destination owner's normal write
surface: copy the Markdown draft through the Wiki-owned curation process, then
append the sanitized milestone through Second Brain's public CLI/API and
refresh its ecosystem map. Do not copy private corpus rows, learner state,
triage history, or decision evidence during that application.

## Existing prototype write path

Use Second Brain's own interface from its repository root:

```text
python3 second_brain.py refresh-ecosystem-map
python3 second_brain.py register-creation hapa-language-node --target-type hapa_node --actor-name Codex --relation released_sanitized_application_summary --summary "Hapa Language Prototype 0.1 release packet; candidate content and offline integration boundaries preserved."
python3 second_brain.py register-creation hapa-app-hapa-language --target-type kanban_board --actor-name Overwatch --relation canonical_delivery_board --summary "Canonical Hapa Language build board and release evidence index; read live closure state from Overwatch."
python3 second_brain.py register-node-telemetry hapa-language-node --target-type hapa_node --target-label "Hapa Language" --agent-name Codex --event-type creation --relation-type released_verified_local_prototype --source-system hapa-language --intensity 0.9
python3 second_brain.py register-node-telemetry hapa-app-hapa-language --target-type hapa_project --target-label "Hapa Language Overwatch Kanban" --agent-name Codex --event-type creation --relation-type canonical_delivery_board --source-system hapa-overwatch-kanban --intensity 0.9
python3 second_brain.py node-space --limit 400 --activity-limit 400
```

Those commands apply the earlier prototype summary. They append owned
attribution/telemetry records and refresh derived ecosystem projections through
the Second Brain application. They do not apply the new data-foundation packet
or make Second Brain the source of truth for native Cards, learner state,
application runtime, Git history, board events, or delivery receipts.

For the new milestone, review the exact staged JSON and Wiki page first. A
future application should use a distinct milestone handle,
`hapa-language-data-foundation-2026-07-16`, preserve its
`staged_unapplied`/blocker truth until destination-owned evidence changes it,
and record provenance back to `hapa-language-node` and
`hapa-app-hapa-language`.

## Retrieval acceptance

The prototype writeback is complete only when Second Brain's owned `node-space`
graph retrieves both exact keys as nodes, edges, and activity records:

- `hapa-language-node`
- `hapa-app-hapa-language`

The new data-foundation writeback additionally requires the exact milestone
handle `hapa-language-data-foundation-2026-07-16` to resolve with provenance to
those owners and the approved canonical Wiki page to be retrievable. Generic
keyword search can return broader linguistic material and is not the acceptance
oracle for project handles. Evidence must distinguish a successful local
node-space lookup from a staged outbox file, live Overwind delivery, public
publication, or external production availability.

## Truth boundaries carried forward

- Bundled linguistic material: `candidate_not_accepted_for_teaching`.
- Anvil: local reversible validation only; no forge, apply, or custody transfer.
- Overwind: deterministic offline handoff only; no live transport in the app.
- Imported Card-plane receipt: strict operator attestation whose producer and
  actual Postgres durability are not cryptographically verified offline.
- Second Brain record: sanitized retrieval/lineage memory, not runtime or
  learner source truth.
- Historical WikiDict: verified physical custody, not lexical equivalence,
  expression absence, conventional usage, or teaching truth.
- Opportunity Lab: 30 production resource gaps and zero candidates until
  independent evidence and exact pair/domain calibration exist.
- Current refresh: the dated capacity failure is expired historical evidence;
  each production phase requires a fresh append-only live receipt. No current
  snapshot or freshness claim exists yet.
- Historical full-data backup: fully verified and restored offline in
  isolation; same-device legacy-v3 custody is not current-snapshot, expanded
  application-state, or independent-device disaster recovery proof.
- Data-foundation outbox and Wiki draft: staged only, not canonically applied.
