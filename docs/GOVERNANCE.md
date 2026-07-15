# Evidence Review and Curated Views

Status: domain, service, authenticated API, JSON CLI, smoke, and browser workbench implemented
Board card: `hlang-review-workbench`
Canonical requirements: `GOV-001..006`, ADR 0005, and the Hapa Protocol Standards

## Purpose

Hapa Language needs accountable review without turning one reviewer, one vote, one
community, or one synchronized replica into universal language truth. The
governance spine therefore records local-private review work as an append-only
overlay on an exact immutable claim or contribution version.

The overlay can attest evidence, preserve a challenge, narrow scope, defer a
decision, exclude deprecated material from a local serving view, record a terminal
retraction, or accept a sufficiently separated claim for teaching in a local
curated view. It never edits the base Claim, Card, or contribution. It never treats
technical integrity, account ownership, or a role declaration as verified cultural
authority.

## Truth and custody boundary

- A `review_case` is `local_private` with export class `never`, matching the
  ledger/storage custody vocabulary.
- Exactly one deterministic case exists for one target kind, stable target ID, and
  committed target version.
- The target reference retains its Card, origin actor, immutable snapshot digest,
  base scope, base facets, base status, and competing-claim references.
- Review actions append; they are not edited, reordered, or removed.
- A local curated view is also `local_private` and identifies itself as
  `local_curated_projection_not_consensus`.
- The base Claim, Card, and contribution remain unchanged byte-for-byte.
- Authority is always stored as `declared_not_verified`, including teaching
  curator declarations. This prototype does not verify social or institutional
  authority merely because a schema passes.

This distinction is intentional: a valid record proves that a declared actor made
a scoped decision and that the history is internally consistent. It does not prove
that the actor speaks for a whole community, that a linguistic account is true, or
that a lesson works.

## Seven review actions

| Action | Effect in the local projection | Guardrail |
| --- | --- | --- |
| `attest` | Adds one scoped facet. | The exact matrix is `community_reviewer → community_attested`, `domain_expert → expert_reviewed`, and `corpus_reviewer → corpus_supported`. A registered evidence reference is mandatory. |
| `challenge` | Adds a scoped `disputed` facet and a visible unresolved decision. | Must include registered evidence, a related competing Claim, and named evidence still needed. It never resolves itself. |
| `narrow` | Replaces the effective serving scope with a strict subset. | Requires registered evidence. It resolves only explicitly cited, still-unresolved, overlapping challenge/defer/deprecate action IDs. |
| `defer` | Adds an unresolved deferral. | Must name the evidence still needed. Candidate history stays visible; deferral does not imply rejection or acceptance. |
| `deprecate` | Adds a scoped serving exclusion. | Requires registered evidence and remains unresolved until an eligible later narrowing explicitly cites it. |
| `retract` | Terminally excludes that exact target version. | Only the target originator may retract, the action covers the full current effective scope, and nothing later may resurrect that version. |
| `accept_for_teaching` | Adds a historical scoped teaching-acceptance facet to a committed Claim. | Requires a concrete language/community scope, a separate community attestation, a separate `teaching_curator`, qualifying evidence plus a rights/license marker, and zero overlapping unresolved decisions. Contributions cannot take this action. |

Several validation facets may coexist. A Claim may remain candidate, disputed,
expert-reviewed, deprecated in an earlier scope, and locally accepted for teaching
in a later narrower scope without flattening those records into one reputation
score. Cultural/linguistic evidence and pedagogical evidence remain separate
identifiers; the action contract never merges them into one confidence number.

## Scope and dissent

Every target and action carries the complete plural scope surface:

- languages;
- regions;
- communities;
- age groups;
- registers;
- interaction contexts;
- media; and
- time qualifiers.

An empty list means the target did not enumerate that dimension; a review action
cannot use emptiness to broaden a dimension that the current target already
populates. Temporal qualifiers are preserved as data. The prototype treats unequal
explicit `as_of`, `from`, `to`, `start`, or `end` values as non-overlapping, but it
does not invent general interval semantics for arbitrary time notes.

A challenge includes its statement, competing Claim IDs, registered evidence, and
the further evidence that could resolve or narrow it. A curated view keeps the challenged target and any
included competing Claim in `dissent_claim_ids`; dissent remains a member of the
included set rather than disappearing into an exclusion bucket.

## Separation of duties

The reducer enforces a visible three-lane minimum for teaching acceptance:

1. the target origin actor;
2. an independent, in-scope `community_reviewer` attestation for a concrete
   community; and
3. a different actor declaring the `teaching_curator` role.

One actor may declare several roles for routing and disclosure, but changing role
labels never resets actor history. The originator may only retract. An actor who
attested, challenged, or resolved a blocker cannot later settle teaching
acceptance. A challenge resolver cannot be the originator, the challenge author,
or the sole positive attester. Every action retains one separate `review_domain`,
roles, conflicts, and an authority scope containing all eight decision-scope
fields. The decision must fit within that declaration. These remain actor-authored
declarations, not Hapa verification.

Contribution review remains proposal-only. A contribution can be attested,
challenged, narrowed, deferred, deprecated, or retracted. It cannot directly
receive `accept_for_teaching`, mutate its Card, or publish a teaching Claim. A
future accepted Claim must be a separately committed target with its own identity,
evidence, origin, scope, and governance history.

## Append-only transition and replay contract

The exact target version deterministically produces one `review_case_id`. An
idempotency key and that case ID deterministically produce one `review_action_id`.
Each action stores:

- a contiguous sequence number;
- the immediately previous action ID;
- the idempotency key;
- the canonical command digest;
- server-supplied UTC occurrence time;
- actor, declared review domain, and full eight-field authority scope;
- full decision scope, facet, reason, registered evidence references, evidence
  still needed, dissent, and explicitly resolved action IDs; and
- extension data under the normal Hapa extension namespace rules.

Registered evidence identifiers use the `evidence:`, `source:`, `rights:`,
`license:`, or corresponding `hapa://hapa.language/...` registry namespaces. The
adapter integration must additionally prove that each identifier exists and is
eligible for the requested action.

Replaying the same key and canonical command returns the existing action and never
appends a duplicate. Reusing the key for a changed command fails with
`idempotency_conflict`. Naming an old head fails with `stale_review_case`. Unknown
fields, scope broadening, authority-scope mismatch, role/facet mismatch,
originator role switching, missing evidence/rights, uncited or non-overlapping
resolution, unresolved teaching blockers, partial terminal retraction,
contribution promotion, and post-retraction actions all fail closed with stable
contract errors.

Challenge, defer, and deprecate actions enter an unresolved index by action ID.
Teaching acceptance never auto-resolves them. A narrowing action may cite a subset
of those IDs; only cited overlapping records move to resolved history. Uncited
records remain active. A challenge appended after teaching acceptance suspends the
active teaching set in the overlapping scope while the historical
`accepted_for_teaching` facet remains recoverable.

Retraction is terminal for the exact target version. A later, legitimate recovery
must create a new committed Claim version or fork, with a new target identity or
version and therefore a different deterministic case. The terminal case remains
recoverable as history.

## Linear projections

`project_review_case` validates and folds base facets, actions, dissent links,
actor declarations, exclusions, and the current head in one pass. Its work is
linear in the size of the case rather than repeatedly scanning all prior actions
for every facet or Claim.

`build_curated_view` first indexes cases by target ID and version, then visits each
base Claim once. It emits:

- included Claim IDs;
- included dissent Claim IDs;
- explicit exclusions and their action history;
- one entry for every base Claim, including retracted or deprecated targets;
- base snapshot digests instead of rewritten Claim payloads;
- full effective scope, plural facet records, dissent, action IDs, and current
  local serving status; and
- explicit unresolved decisions, resolved decisions with resolver IDs, and
  teaching-acceptance scopes with their suspension action IDs; and
- a deterministic view ID derived from Card, scope, exact Claim versions, review
  heads, and curator.

The projection does not mutate its inputs. Rejected, deprecated, and retracted
material stays inspectable through entries and action references even when it is
not served.

## C01 competing-claim proof

The focused fixture uses the two real C01 Japanese `ko/so/a` Claim records. One
case appends a declared expert-review attestation. The other appends a scoped
challenge that cites the first Claim as a competing account and asks for a
contemporary interaction corpus plus multiple situated Japanese reviewers.

The resulting local view:

- includes both immutable Claims;
- marks both as visible dissent;
- retains each Claim's full candidate facet and scope;
- appends the new attested and disputed facets without rewriting either Claim;
- accepts neither Claim for teaching; and
- remains explicitly local-private and non-consensus.

This is the Prototype 0.1 competing-claim gate. It demonstrates accountable
plurality, not a completed Japanese community review.

## Cross-process mutation lock design

`CrossProcessMutationLock` acquires an
exclusive advisory lock on a current-user-owned, regular, mode-`0600` file. It
rejects symlink paths where the host exposes `O_NOFOLLOW`, has a bounded timeout,
uses monotonic time, and always unlocks and closes its descriptor.

Focused tests spawn two separate Python processes and prove that one guarded
read/modify/write region increments exactly twice. A second test holds the lock in
one process and proves that a contender receives a bounded
`MutationLockTimeout`.

The shared service uses the helper around the complete private mutation and
public aggregate append critical sections: idempotency replay lookup, current
projection/version read, feed-head calculation, event append, and projection
write. Existing SQLite transaction and busy-timeout behavior remains necessary;
the process lock closes the cross-process read/check/write race for the app's
file-backed state. A focused service test holds the lock in one spawned process
and proves that a mutation in another returns the bounded, stable
`mutation_lock_unavailable` result without appending an event.

Governance storage is linear in action count. The open event stores one immutable
empty-case header. Each later event stores exactly one `last_action` plus a
fixed-size current summary; it never repeats the growing `actions` array. The
service reconstructs exact ordered history from those events and validates the
whole case in one linear pass. Replaying an older idempotency key after later
actions reconstructs the original prefix and returns that action's original case
snapshot, while the current head remains unchanged. The 80-action focused gate
proves exactly 80 stored action copies, near-flat first/second-half byte size,
deterministic rebuild, and exact prefix replay.

Rebuild order comes from the case's contiguous `aggregate_version`, never its
wall-clock timestamp. Duplicate, missing, non-positive, or colliding versions
fail closed. A focused reversed-clock fixture stores action version 2 before
header version 1 in timestamp order and still rebuilds the exact case.

## Adapter evidence lanes

The adapter proves local registration and lane eligibility in addition to the
domain's identifier-shape checks:

- `linguistic_cultural` accepts committed source references, committed Claim
  references, and eligible source rights markers;
- `pedagogical_effectiveness` accepts only minimized public aggregate or review
  event references; and
- `rights_provenance` accepts only registered markers backed by both a source
  license record and permitted-use statement.

These three codes are the application adapter's bounded interpretation of
`actor.declared_authority.review_domain` and the browser labels that control
“Evidence lane.” The reusable governance reducer retains the underlying Hapa
contract's descriptive review-domain semantics; it does not hard-code this
application catalog. The service enforces the catalog both before append and
when rebuilding adapter-owned history.

Private learner, lesson, contribution, and practice events are never registered
as governance evidence. A private-event canary and cross-lane mismatch matrix
fail closed before append. For teaching acceptance, the rights marker must refer
to a qualifying source cited by the same action. Claim-validation attestations
and teaching acceptance are explicitly bound to `linguistic_cultural`, so a
pedagogical declaration cannot manufacture a community, expert, or corpus
validation facet. Pedagogical registration considers only the latest current
eligible public projection: prior event IDs disappear when replaced, and the
event ID plus stable aggregate identity both disappear when the aggregate is
invalidated, withdrawn, stale, recalculation-required, or rejected. The
invalidation event itself is never positive evidence.

## Contract files and focused evidence

- Domain reducer: `hapa_language/domain/governance.py`
- Mutation-lock primitive: `hapa_language/mutation_lock.py`
- Action schema: `schemas/review-action.schema.json`
- Case schema: `schemas/review-case.schema.json`
- Curated-view schema: `schemas/curated-view.schema.json`
- Domain, C01, schema, complexity, and cross-process tests:
  `tests/test_governance.py`

The schemas use JSON Schema Draft 2020-12, reject unknown top-level and nested
contract fields, encode the exact seven-action vocabulary, constrain action/facet
pairs, retain full scope, and make local custody and declared authority constants.

## Implemented adapters

The authenticated loopback routes are `GET /v1/governance/review-cases`,
`POST /v1/governance/review-cases/open`, `POST
/v1/governance/review-cases/actions`, and `POST
/v1/governance/curated-views/project`. Stored mutations require an idempotency
key and exact expected version; same-origin browser writes also require the
session CSRF token. The JSON CLI exposes the same operations as `governance
cases|open|act|view`. API `dry_run: true` and CLI `--dry-run` share the same
copied-ledger service transition and byte-equivalent canonical plan for open and
act; neither requires an idempotency key or changes live event history. The
snapshot copy is intentionally guarded by the same bounded cross-process
mutation lock, returning `mutation_lock_unavailable` on timeout rather than a
potentially torn plan.

Contribution targets hand off by exact stored projection version. Missing scope
dimensions become explicit empty dimensions in the review target rather than an
invented population claim. The target remains a contribution and the reducer
forbids direct teaching promotion.

The NeonBlade Evidence Review Studio at `#review` consumes these routes. It keeps
case selection, action head/version, declared authority, evidence lane, dissent,
unresolved decisions, and local curated-view truth visible. It does not use
browser storage, does not render untrusted data with `innerHTML`, and degrades to
read-only explanatory states when session, route, content, or network capability
is absent.
