# Data Foundation and Opportunity Lab UI

Status: implemented UI contract, 2026-07-17
Audience: learners, curators, operators, API/CLI implementers  
Authority: read surfaces and local-private candidate workflow only

## Purpose

The Data Foundation view answers a nontechnical question: *what language data is actually safe and available on this machine?* Its primary protected response reports the six initial WikiDict languages, corpus/query state, direction coverage, freshly measured current-refresh capacity, backup truth, managed jobs, opportunity-science state, and the read-only hybrid storage boundary. An independent protected read projects existing current-refresh acquisition, snapshot, lineage, and gate evidence without measuring or mutating it.

The Opportunity Lab is a resident master/detail workbench for expression-opportunity hypotheses. It keeps scientific confidence separate from learning value and exposes evidence, counterevidence, realization class, calibration, value factors, uncertainty, review cost, hard gates, typed obligations, lineage, decisions, Card-marker receipts, and candidate-draft state.

Neither view creates teaching authority. Every opportunity remains candidate-only, not accepted for teaching, and not published. A mapping seed is not a translation or lexical gap. A resource gap routes to data repair and is never presented as evidence that another language cannot express a meaning.

## Authentication and browser boundary

The views reuse the application’s automatic first-party loopback session:

- the browser calls `POST /session/bootstrap` with the first-party intent header;
- the session credential stays in a same-origin HttpOnly, SameSite=Strict cookie;
- browser mutations use the page-scoped CSRF value plus an idempotency key;
- no access token, bootstrap code, bearer, cookie, or CSRF value is persisted in local storage, session storage, IndexedDB, URL state, or a form field;
- all requests use `credentials: "same-origin"` and `cache: "no-store"`;
- mutation retries reuse the exact body and idempotency key until the server acknowledges them or the operator changes the form.

The UI intentionally has no token/code input. If the protected route returns 401/403, the surface becomes unauthorized and directs the user back through the automatic same-origin handshake.

## Protected read contracts

### Data Foundation

`GET /v1/data-foundation/status`

Expected envelope:

```json
{
  "schema_version": "hapa.language.data-foundation-status.v1",
  "truth_status": "...",
  "languages": [
    {
      "language": "en",
      "label": "English",
      "snapshot_state": "historical",
      "snapshot_id": "...",
      "revision": "...",
      "license": "...",
      "local": true,
      "verified": true,
      "current": false,
      "stale": false,
      "eligible_rows": 0,
      "quarantined_rows": 0
    }
  ],
  "corpus": {"physical_rows": 0, "query_state": "..."},
  "coverage": {"direction_count": 30, "available_directions": 0, "resource_gap_directions": 30},
  "disk": {
    "volume_total_bytes": 0,
    "immediately_free_bytes": 0,
    "important_usage_available_bytes": null,
    "important_usage_measurement_status": "measurement_unavailable",
    "estimated_reclaimable_bytes": null,
    "build_peak_bytes": 0,
    "untouched_reserve_bytes": 0,
    "available_for_start_gate_bytes": 0,
    "required_current_bytes": 0,
    "capacity_status": "...",
    "capacity_basis": "...",
    "measured_at": "...",
    "expires_at": "...",
    "capacity_receipt_sha256": "...",
    "capacity_receipt_state": "live"
  },
  "backup": {"status": "...", "verified": false, "storage_truth": "...", "path": "..."},
  "jobs": [],
  "opportunity_science": {"status": "...", "candidate_count": 0, "resource_gap_count": 0, "calibration_status": "..."},
  "hybrid_projection": {
    "schema_version": "hapa.language.hybrid-projection-status.v1",
    "truth_status": "not_built",
    "authority": {"canonical_store": "hapa_language_sqlite", "active_read_fallback": "hapa_language_sqlite"},
    "elasticsearch": {"status": "not_built", "shadow_only": true, "serving_activation_performed": false},
    "redis": {"status": "bounded_contract_only_socket_transport_not_wired", "authority": false},
    "overwind": {"status": "reviewed_card_events_only_live_delivery_not_wired", "corpus_store": false},
    "read_only": true,
    "network_used": false,
    "state_mutated": false,
    "alias_activation_performed": false,
    "sqlite_remains_canonical": true,
    "accepted_for_teaching": false
  },
  "candidate_only": true,
  "accepted_for_teaching": false
}
```

The browser always renders rows for `en`, `it`, `ja`, `zh`, `vi`, and `ko`, in that order. Missing response rows render as unavailable—not missing, empty, local, verified, or current. Supported snapshot labels include current, verified, local, historical, current-debt, partial, stale, quarantined, missing, and unavailable. Color is redundant with symbols and text.

The backup panel shows both verification and `storage_truth`. In particular,
same-device redundancy must not be described as device-loss protection. The
disk panel distinguishes immediately allocatable bytes from optional macOS
important-usage/reclaimable estimates, shows the build peak and untouched
reserve separately, and displays the measurement and expiry times. A null
important-usage value is rendered as unavailable rather than zero. Capacity is
a short-lived permission observation; it is neither snapshot proof nor a
permanent blocker.

The hybrid panel consumes that embedded pure projection. It shows the
canonical SQLite fallback, Elasticsearch shadow receipt state and exact
observed/expected counts, the bounded Redis contract state, and the
reviewed-Card-only Overwind boundary. Unknown or invalid fields never become a
success default. The panel has no build, alias, route, cache, delivery, or Card
review control. The dedicated API/CLI projection is
`GET /v1/data-foundation/hybrid-projection` / `data hybrid status`; the browser
receives the same object inside its existing Data Foundation status response.

### Current refresh

`GET /v1/data-foundation/current-refresh`

The compact WikiDict current-refresh panel is an independent protected read.
It shows the pinned snapshot date and truth state, verified records out of the
locked 24-record acquisition closure, downloaded and expected bytes, latest
capacity-receipt freshness and timestamps, production/synthetic/unsealed
snapshot counts, active and previous lineage IDs, and acquisition/build/
activation/rollback gate status with reason codes.

The browser consumes only the server's closed projection. It does not measure
capacity, calculate missing bytes, validate receipts, infer readiness, or
repair state in JavaScript. Unknown fields are dropped. If the current-refresh
route is unavailable, that panel fails closed without erasing a separately
valid historical Data Foundation response.

`Refresh read-only status` requests only this projection. It is deliberately
separate from `Refresh local truth`, whose older Data Foundation status
contract performs and appends a fresh capacity preflight. Initial view loading
may request both independent panels; neither response is presented as the
other one's evidence.

The projection portion of this panel is status-only. Its response declares
`network_used: false`,
`state_mutated: false`, `read_only: true`, and
`mutation_surfaces_exposed: false`. Its snapshot inventory is explicitly
receipt/content-address/byte-size verification, not a deep database verification
or a lexical or teaching claim. Build, activation, rollback, and
production-current coverage therefore stay blocked rather than being inferred
from a same-size database or active-pointer ID alone.

#### Durable operator console

- `GET /v1/data-foundation/current-refresh/jobs`
- `GET /v1/data-foundation/current-refresh/jobs/{job_id}`
- `POST /v1/data-foundation/current-refresh/jobs`
- `POST /v1/data-foundation/current-refresh/jobs/{job_id}/actions`

The adjacent console is a separate authenticated mutation surface. It can
queue plan, fetch, staged build, and deep verification jobs; display their
typed state, exact version, bounded progress, capacity expiry, and safe error;
and issue compare-and-set cancel, resume, or recover actions. It never offers
activation, rollback, pointer repair, or a caller-selected source/path.

Fetch keeps its network checkbox disabled unless the fetch operation is
selected. Checking it grants only `allow_exact_wikimedia_https` for the pinned
manifest; it is not general network permission. Stored commands receive a
one-shot page-generated idempotency key. The automatic same-origin session
supplies page-memory CSRF, so neither token nor bootstrap code is displayed or
placed in a URL.

The service responds after the append-only queue record is durable. A leased
background worker owns long work, and the page polls the protected ledger for
progress. Running cancellation is cooperative, destructive-looking cancel is
confirmed, and interrupted/blocked work retains explicit retry and recovery
controls. The browser does not automatically replay an ambiguous mutation
failure; it refreshes the ledger so the stable job ID and version remain the
authority. All controls are native keyboard-focusable elements, progress and
state updates are announced through polite live regions, and forced-color and
reduced-motion modes preserve the same information.

### Wiktionary core-six acquisition

The separate Wiktionary panel reads
`GET /v1/data-foundation/wiktionary-acquisition`. Its four readouts show exact
18-member receipt presence, six edition-relation receipt presence, retained-byte
lower bound versus the locked 2,161,846,753 bytes, cohort receipt presence, and
the server-returned production readiness blockers. Status explicitly says that
current deep integrity is not recomputed. The final `acquire` phase and the
explicit `verify` worker rehash and reparse the cohort and record separate
atomic hash-bound deep evidence in their durable job results. Completion
requires canonical production lock/receipt/vault identity and exact 18/6 byte
closure; fixture identity or any tampered evidence fails closed without a
remaining `complete`/deep/count/digest subset. The browser validates all
six ordered groups and all three ordered artifact roles per group and drops
any response that overclaims query, extraction, backup, promotion, or teaching
authority. Rights copy keeps attribution, contributor-history, and ShareAlike
obligations visible.

Its durable console uses the acquisition job list/detail/submit/action routes.
Only `plan`, `acquire`, and `verify` appear. The exact-network checkbox is
disabled except for `acquire` and sends only
`allow_exact_locked_wikimedia_https`; no URL, mirror, filename, destination,
or chunk control is resident. The same automatic session, CSRF, idempotency,
lease polling, compare-and-set control, forced-color, reduced-motion, and
fail-closed ambiguity rules apply. Completion means source-byte custody only,
not a queryable language foundation. See
[exact core-six Wiktionary acquisition](WIKTIONARY_ACQUISITION.md).

### Opportunity list and detail

- `GET /v1/opportunities`
- `GET /v1/opportunities/{opportunity_id}`

The list envelope is expected to include `truth_status`, `page`, and `opportunities`, with the fixed candidate/teaching boundary at the envelope and record levels. List summaries never substitute for the exact detail response.

The detail envelope is expected to include:

- `opportunity` — exact expression-opportunity record;
- `score` — deterministic value receipt, calibration, hard gates, exclusions, and component evidence;
- `current_decision` and `decision_history` — append-only curator state and exact expected version;
- `marker_receipt` — present only after a successful candidate marker;
- `forge` or `card_forge` — `gate_results`, `missing_content`, `marking_allowed`, `drafting_allowed`, route, and reason codes when available;
- `draft` — candidate proposal and typed missing content, never a finished or published Card;
- `candidate_only: true` and `accepted_for_teaching: false`.

Unknown fields are dropped by the browser projection. The UI uses `textContent` and DOM constructors; it never renders response HTML.

## Filters and value display

The list filters locally over the protected projection by:

- source language;
- target language;
- discovery method;
- domain;
- truth, review, calibration, resource-gap, or mapping-seed status.

Scientific confidence is shown independently from total learning value. The factor dossier exposes the returned integer basis-point components, including uncertainty and review cost, plus evidence and score digests. A missing score is rendered as unavailable; the browser never estimates one.

## Mutation contracts and gates

Exact routes:

- `POST /v1/opportunities/{opportunity_id}/triage`
- `POST /v1/opportunities/{opportunity_id}/mark`
- `POST /v1/opportunities/{opportunity_id}/draft`

Every mutation requires:

- an authorized same-origin session;
- page-scoped CSRF authority;
- the advertised exact or templated capability route;
- a valid portable actor ID and reason code where applicable;
- exact detail and expected decision version;
- the record-level candidate-only, not-teaching, and not-published boundary;
- an idempotency key bound to an immutable retry body.

Triage body:

```json
{
  "action": "needs_evidence",
  "reason_code": "reason:curator:reviewed",
  "evidence_ids": [],
  "actor_id": "curator:local",
  "expected_version": 0,
  "occurred_at": "2026-07-16T00:00:00.000Z",
  "extensions": {"ui_surface": "opportunity_lab", "authority_boundary": "candidate_only_local_private"},
  "dry_run": true
}
```

Allowed triage actions are `needs_evidence`, `shortlist`, `defer`, `reject`, `route_data_repair`, and `supersede`. An uncalibrated pair can be routed only through evidence/defer/data-repair/reject paths. A resource gap can use only `route_data_repair`. Shortlisting requires inspectable evidence IDs.

Mark body:

```json
{
  "actor_id": "curator:local",
  "expected_version": 0,
  "reason_code": "reason:curator:reviewed",
  "evidence_ids": ["evidence:..."],
  "dry_run": true
}
```

Marking is disabled for resource gaps, uncalibrated pairs, rank-ineligible scores, missing evidence, blocking counterevidence, duplicate/superseded candidates, failed provenance/rights/integrity/resource gates, or an explicit forge `marking_allowed: false`.

The service resolves this compact command only from the immutable full current
score receipt and the exact candidate content packet stored under
`hapa.language.card-forge-content`. A legacy summary-only score cannot be used.
The curator action is appended only after every non-action gate passes.

Draft body:

```json
{
  "marker_receipt_id": "marker:...",
  "content_inputs": {
    "natural_target_explanation": "...",
    "pronunciation_evidence_ids": ["evidence:..."],
    "rights_cleared_context_ids": ["context:..."],
    "register_scope": "..."
  },
  "dry_run": true
}
```

Drafting requires the marking gates plus an exact marker receipt and no explicit forge drafting denial. Optional content is omitted rather than invented. The service can return typed missing evidence/content; the UI displays those obligations instead of silently filling them.

Because the marker digest binds content, any refinement that changes the
packet returns `marker_receipt_stale`; the exact refined packet must be marked
again before it can be drafted. This prevents an explanation, pronunciation,
context, or register change from bypassing curator review.

Dry run is checked by default. A dry-run response is never labeled durable. For non-dry-run responses, the UI displays only returned canonical receipt fields and then refreshes the list and exact detail. A response without an inspectable receipt does not produce a saved-state claim.

## Operational states

Both views explicitly implement:

- loading — work is visibly in flight;
- unauthorized — same-origin session authority is absent;
- offline — prior browser content is not presented as a current protected read;
- unavailable/error — route or response failed without inferred state;
- empty — protected response contains no records or filters have no matches;
- partial — declared resource or projection debt remains visible alongside valid rows;
- stale — mutations still require a fresh exact expected version;
- quarantined — affected data remains outside discovery and Card forging.

## Keyboard, mobile, motion, and forced colors

- The opportunity collection is a vertical listbox. Up/Down, Home, and End move focus without triggering a read; Enter selects and opens/focuses exact detail; Escape returns to the selected record.
- The resident desktop dossier uses an independently scrolling master/detail console. Changing selection resets the dossier scroll position.
- At 860 px and below, the dossier stacks and `scrollIntoView()` reveals the selected result. Reduced-motion users receive an immediate jump.
- Every dynamic collection and mutation has an ARIA live state. Color is never the sole status channel.
- Controls remain at least 42 px tall. Responsive layouts collapse through 1120, 860, and 620 px breakpoints.
- `prefers-reduced-motion` freezes selection motion; `forced-colors` supplies explicit borders and selected-state highlighting.
- No external asset, font, script, analytics call, or network dependency is introduced.

## NeoBlade implementation audit

Scope: `web/index.html`, `web/app.js`, `web/styles.css`; static audit because socket binding is unavailable in the managed sandbox.

| Section | Score | Evidence |
| --- | ---: | --- |
| A. Tokens and identity | 2 | Hapa readout/token mappings and semantic resource/quest hues are reused at `web/styles.css:1068`; no external palette is introduced. |
| B. Cards and components | 2 | Six custody records start at `web/index.html:922`; Opportunity Lab Hapa Cards and the resident dossier start at `web/index.html:960`, with state, provenance, receipts, and text-redundant boundaries. |
| C. Motion | 2 | Reduced-motion handling is explicit at `web/styles.css:1365`, and stacked selection reveal chooses `auto` at `web/app.js:2959`. |
| D. Operator functionality | 2 | The independent-scroll master/detail console is defined at `web/styles.css:1103`; exact detail rendering and selection consequences are handled at `web/app.js:2746`. |
| E. Protocol gates | 2 | Data reads begin at `web/app.js:2561`; action gating and CSRF/idempotent mutation handling begin at `web/app.js:2887` and `web/app.js:3103`. |

Total: 10/10, Grade A, subject to a live-browser visual re-audit when the loopback server can bind.

## Verification

Focused checks:

```sh
node --check web/app.js
python3 -m unittest tests.test_current_refresh_surfaces tests.test_data_foundation_ui
python3 -m unittest \
  tests.test_ui_static \
  tests.test_design_accessibility \
  tests.test_security_release.BrowserSessionConnectionReleaseTests \
  tests.test_documentation_ui \
  tests.test_contribution_studio_ui \
  tests.test_conflict_ui \
  tests.test_governance_ui \
  tests.test_portfolio_ui \
  tests.test_library_graph_ui
git diff --check -- web/index.html web/app.js web/styles.css tests/test_data_foundation_ui.py docs/DATA_FOUNDATION_UI.md
```

The HTTP socket tests are separate and require an environment that permits loopback binding.
