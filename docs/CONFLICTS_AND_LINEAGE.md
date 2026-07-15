# Artifact conflicts, lineage, and explicit convergence

Status: implemented Phase A domain/transport and Phase B resident workbench
Public payload: `hapa.language.artifact-lineage.v1` / `artifact_lineage`  
Feed event: `peer.artifact_lineage.published`

## Boundary

Hapa converges on a set of signed lineage receipts. It does not converge on one
linguistic or cultural winner. A receipt contains exact content references,
actor/card/scope/evidence/governance references, merge policy, publication
policy, and an inverse declaration where an inverse is safe. It never contains
the referenced artifact payload.

An `ArtifactRef` has exactly four fields:

```json
{
  "artifact_kind": "claim",
  "artifact_id": "urn:hapa:claim:example",
  "version": "1.0.0",
  "digest": "64 lowercase hexadecimal characters"
}
```

`version` may be `null` only for immutable `media`; its digest is then the
version anchor. The origin key is deliberately not copied into every reference.
It is established by `actor_ref.key_id`, the receipt origin key, the signed event
envelope, and the origin-owned feed declaration.

## Exact action record

The action schema rejects unknown fields. Every record contains:

- schema/action identity, action, top-level strategy, and UTC time;
- `actor_ref {actor_id, key_id}` and Card ID/version;
- exact `inputs`, `result`, and compare-and-set `expected_heads`;
- full linguistic/cultural scope or `null`;
- exact evidence and governance references;
- typed presentation or withdrawal metadata where applicable;
- compensation target, public receipt-only policy, canonical request digest,
  append-only inverse declaration, and `extensions: {}`.

Identity and human-readable publication text use different predicates. Action,
actor, Card, Artifact, compensation, and presentation-section identities are
bounded opaque ASCII tokens matching `[A-Za-z0-9][A-Za-z0-9:._/-]*`; they do not
accept whitespace or direct prose. Human-readable values in the seven scope
lists are explicit public publication channels. Their shared `publicIdentifier`
predicate requires a nonblank value, denies every C0/C1 control and the
surrogate range `U+D800–U+DFFF`, and counts Unicode scalar values for the field
length bound. Python, Draft 2020-12 Schema, and Node use the same literal
patterns rather than their differing built-in whitespace tables.

The complete string-field audit is:

| String class | Action/receipt fields | Enforced boundary |
| --- | --- | --- |
| Fixed protocol vocabulary | schema and payload versions; action; strategy; presentation form/density/media visibility; publication values; withdrawal state; inverse action | exact constant or closed enum |
| Opaque identity tokens | action and compensation IDs; `actor_ref.actor_id`; `card_id`; every `ArtifactRef.artifact_id`; presentation `collapsed_sections` | ASCII token grammar plus per-field length; lineage action prefix where applicable |
| Signing and transport identities | lineage `feed_id`, `actor_ref.key_id`, receipt `origin_key`, derived receipt/event/projection IDs | opaque token or narrow key grammar, or exact digest-derived prefix |
| Machine facts | Artifact kind, semantic version, SHA-256 digests, UTC timestamps, withdrawal reason code | dedicated closed grammar and/or relational derivation |
| Human-readable public labels | scope `languages`, `regions`, `communities`, `age_groups`, `registers`, `interaction_contexts`, and `media` | bounded nonblank Unicode scalar text; explicit publication review required |
| Closed or absent channels | lineage v1 `extensions`; envelope `actor_pseudonym`, `correlation_id`, `causation_id` | exactly `{}` or exactly `null` |

The opaque grammar blocks a direct whitespace sentence in an identity field,
but syntax is not a privacy oracle: an opaque token can still encode a name or
address. Identity values therefore require registry/publication authority, and
scope labels require explicit semantic publication review. Canary detection,
prohibited-key scanning, empty extensions, and null-only envelope metadata
close known structural channels; they cannot infer whether permitted public
label text is semantically private.

Scope windows, when present, use canonical UTC timestamps ending in `Z`, with
`start` not later than `end`. ArtifactRef arrays use canonical wire order;
Python and Node reject a signed unsorted set rather than silently normalizing it.

The registered actions are:

| Action | Required effect | Knowledge settlement |
| --- | --- | --- |
| `fork` | one exact input and a distinct result; expected head equals input | creates a visible branch |
| `cite` | one or more exact inputs, no result | none |
| `merge` + `explicit_synthesis` | two or more inputs and an exact result | adds a synthesis; inputs remain visible |
| `merge` + `presentation_mvr` | two or more inputs, no result, typed presentation operation | none; presentation only |
| `supersede` | exact inputs/result, exact expected heads, full scope | scoped relation; never a global terminal |
| `retract` | one exact origin-owned target, no result | terminal serving state; history remains |
| `withdraw` | one exact origin-owned target, no result, minimized withdrawal fact | terminal serving state; history remains |
| `compensate` | exact prior nonterminal action ID | appends an inverse; never rewrites history |

Only `presentation.card_form`, `presentation.density`,
`presentation.collapsed_sections`, and `presentation.media_visibility` may use
the presentation multi-value register. Layout, theme, accent, authored text,
claim content, scope, evidence, authority, and source reliability never enter
that simpler merge path.

## Projection rules

`project_artifact_conflicts` is a pure set projection. Its digest is invariant
under receipt permutation and does not use `occurred_at` to choose a winner.

- Same action ID with different canonical requests, or same receipt/transport
  identity with different digests, quarantines every candidate.
- Exact identity/version variants remain visible; no digest wins by arrival.
- Forks and explicit syntheses connect visible epistemic branches without
  erasing their inputs.
- Presentation values use a separate allowlisted multi-value register with
  `epistemic_resolution: none`.
- Scoped supersession is reported separately and leaves the underlying artifact
  globally active.
- Retraction/withdrawal becomes effective only when the signing origin exactly
  owns the target result. Unknown or conflicting origin custody is quarantined.
- Retraction and withdrawal cannot be compensated. Their append-only origin
  proof survives compensation of an earlier producing action, so an indirect
  ancestor compensation cannot resurrect a terminal artifact. Withdrawal never
  advertises an inverse. If both terminal facts exist, the serving lifecycle is
  `withdrawn` and both terminal action IDs remain visible.
- Cyclic ancestry, non-advancing same-identity versions, and an expected-head
  set that differs from mutation inputs fail closed.
- Unresolved input/evidence/governance references are listed as `pending_refs`;
  callers may provide exact locally available references to resolve them. The
  referenced external subset is retained as `available_artifact_refs`, making
  the projection's availability basis explicit and re-validatable.
- Repeating an identical valid or invalid receipt is set-idempotent. Quarantine
  is a sorted set, so a replay does not change projection identity or digest.
  Every rejected input contributes a minimized SHA-256
  `observed_input_fingerprint` without retaining its unsafe body. When the API
  receives `bytes`/`bytearray`/`memoryview`, it hashes those exact bytes before
  classification or deduplication, so distinct encodings remain distinct. When
  an upstream parser has already supplied a mapping, only canonical object
  identity remains observable; key order and original JSON spacing cannot be
  reconstructed or truthfully claimed as byte distinctions.

`validate_conflict_projection` compares the entire supplied projection with a
fresh projection. A non-empty quarantine additionally requires the exact
out-of-band `source_receipts` basis; without that basis, portable/JSON-LD import
rejects the quarantined projection. Rejected payloads are never embedded merely
to make quarantine portable. Against an exact source basis, this prevents both
forging and erasing quarantine and catches any materialized-view mutation.
Without a basis, an empty accepted-only view can prove only its own internal
consistency: it cannot prove that observations were not omitted. Detecting that
omission requires a pinned projection identity plus custody of the observed
input/source basis; deleting quarantine and recomputing outer identities creates
a different view rather than validating against the original pinned view.

JSON Schema cannot express every relational constraint. Runtime validation is
authoritative for exact equality of mutation `expected_heads` to `inputs`,
canonical ArtifactRef array order, digest derivation, scope time ordering,
version advancement, and origin custody. The schema does enforce structural
minimums—including two expected heads for presentation MVR—before that runtime
closure check.

This is technical lineage and custody. It does not prove that an actor's claim,
scope, authority, synthesis, or governance reference is correct.

## Resident conflict workbench

The protected service, API, CLI, and browser workbench share one projection and
one mutation path. `GET /v1/lineage/conflicts` returns the current projection
digest, unresolved conflicts, the exact merge policy, available committed
ArtifactRefs, and distinct custody-state counts. Detail is addressed by exact
artifact identity at `GET /v1/lineage/conflicts/{artifact_id}`;
`GET /v1/lineage/actions` returns exact actions and receipts. The resident 0.1
view materializes local action receipts only. Its reserved `peer_observed`
counter is zero and `peer_observation_status` says resident peer material is
not materialized; explicit peer-event reconstruction remains the Phase A API
described below.

The resident mutation vocabulary is intentionally narrower than the portable
Phase A receipt vocabulary:

| Resident command | Phase A action | Resident guarantee |
| --- | --- | --- |
| `fork` | `fork` | preserve both root and branch |
| `cite` | `cite` | exact Claim/Source closure for the selected Card |
| `compatible_merge` | `merge` + `presentation_mvr` | typed presentation metadata only; no result or epistemic settlement |
| `supersede` | `supersede` | advancing version and explicit full scope |
| `retract` | `retract` | exact local origin only; terminal and payload-free |

Portable `explicit_synthesis`, `withdraw`, and `compensate` receipts remain
fully visible to the Phase A projector. They are not silently translated into
resident `compatible_merge` actions.

`POST /v1/lineage/actions` first compares the caller's
`expected_projection_digest` with the complete current view. Inputs must be an
exact committed artifact in that Card's closure or a result already produced
for that exact Card/version. Citation inputs and every `evidence_ref` must be an
exact Claim or Source in the selected Card's closure. A foreign Card/source,
stale projection, inactive terminal input, changed idempotency payload, private
canary, prose identity, or invalid Unicode fails before either ledger changes.

Action creation is `local_private`: its event is in the non-exportable private
ledger, while the contained receipt is the minimized object intended for
publication. `POST /v1/lineage/publish` supports two explicit modes:

- `queue` signs and stores the exact receipt-only public event and durable
  outbox intent, then reports `local_unacknowledged`;
- `push` additionally requests the existing verified Hypercore append path and
  reports `acknowledged` only after SQLite accepts its immutable receipt.

The three values `local_private`, `local_unacknowledged`, and `acknowledged`
are never inferred from network availability. If a process stops after the
public event/outbox commit but before the private pointer update, reads recover
the deterministic event ID from the exact receipt digest and report
`local_unacknowledged`; retry heals the pointer without a duplicate event or
intent.

`GET`/`POST /v1/lineage/trust` stores local-private pins for exact signing-key
IDs. Unknown keys quarantine. Actor aliases and feed names are observational,
never trust bearers, and a technical trust pin never implies cultural,
linguistic, teaching, or governance authority. Pulled peer replicas remain
observations for explicit Phase A reconstruction and are never inserted into
the local origin ledger. Automatic resident replica discovery/materialization
is not claimed in 0.1.

## Receipt-only withdrawal

Retraction and withdrawal tombstones contain only state, the exact target
reference, and `protected_payload_retained: false`. A withdrawal action also
states `media_access: withdraw_where_possible` and
`replicated_bytes: may_remain`. Extensions are exactly empty for every lineage
v1 action. The complete signed event
is recursively privacy-scanned before the Node sidecar is called and again at
peer reconstruction. That scanner detects registered prohibited field names and
test canaries. It does not classify the meaning of allowed public scope labels;
those must have passed the explicit publication review described above.

## Hypercore and interchange

`lineage` is a registered origin-feed type. Block zero binds its feed ID, feed
key, origin key, schema, and public privacy class. Later blocks must match this
exact contract:

| Feed type | Event type | Aggregate | Payload kind | Payload schema |
| --- | --- | --- | --- | --- |
| `lineage` | `peer.artifact_lineage.published` | `artifact_lineage` | `artifact_lineage` | `hapa.language.artifact-lineage.v1` |

The sidecar applies the same canonical JSON, signature, privacy, feed-position,
ancestry, idempotency, and immutable append-receipt checks as other public feed
types. It also validates the exact receipt/action/ArtifactRef shapes, canonical
request and receipt digests, envelope bindings, terminal tombstone, merge
strategy, presentation allowlist, empty extensions, and origin key before
append—even when a caller bypasses the Python builders. The exact signed
envelope field set is mandatory. Schema/status/optional-field shapes,
aggregate version, derived event ID, normalized payload, and action/envelope
timestamp are bound identically in Python and Node. Lineage v1 sets
`actor_pseudonym`, `correlation_id`, and `causation_id` to `null`; none is an
arbitrary string channel for learner text, canaries, or unbounded metadata.
`reconstruct_artifact_lineage` additionally
pins the logical feed to its sequence-zero signing key and quarantines every
event at a colliding event ID or feed position. Identical invalid event replays
collapse to one transport quarantine fact, while distinct invalid variants keep
different minimized observed-input fingerprints.

JSON-LD remains an interchange projection. Existing bundles are byte-unchanged
when no lineage records are supplied. Optional lineage receipt and conflict
projection nodes with empty quarantine round-trip their complete native contracts under
`hapa:artifact_lineage_receipt` and `hapa:artifact_conflict_projection`.
Quarantined projections are intentionally non-portable without their exact
out-of-band source basis.

## Verification

Focused gates:

```sh
python3 -m unittest \
  tests.test_conflicts \
  tests.test_conflict_sync \
  tests.test_conflict_hypercore \
  tests.test_conflict_interchange \
  tests.test_lineage_workbench \
  tests.test_lineage_surfaces -v
```

The real Hypercore test initializes a lineage origin feed, appends two signed
fork receipts, replicates them to a separate sparse peer, verifies both feed
histories, and proves byte-identical permutation-invariant conflict projection.
