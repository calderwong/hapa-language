# Hapa Language loopback API

## Public documentation assets

`GET /docs`, `GET /docs/manifest.json`, and allowlisted nested paths under
`/docs/` and `/schemas/` are public, no-store runtime assets. The manifest is a
closed registry with SHA-256 digests; unlisted paths, traversal attempts,
symlinks, and changed bytes fail closed. These assets are not `/v1` application
records and do not accept mutations. The browser Docs workspace renders their
UTF-8 Markdown as text without executing embedded HTML or scripts.

Status: Prototype 0.1 bounded contract  
Reviewed: 2026-07-17
Default origin: `http://127.0.0.1:8893`

The API is an adapter over `HapaLanguageService`; it does not implement a second
set of domain transitions. It binds only to a literal loopback address. `/health`
is the sole unauthenticated capability response and is deliberately constant.
`/session/bootstrap` is the automatic first-party browser-session bootstrap,
not a capability endpoint.

## Authority and request contract

- API clients send `Authorization: Bearer <local authority>`.
- The first-party loopback page sends an empty-body `POST /session/bootstrap`
  with the exact `Origin`, `Sec-Fetch-Site: same-origin`, and
  `X-Hapa-Bootstrap: first-party-ui-v1`. The service creates or resumes a
  short-lived HttpOnly, SameSite=Strict session and returns only its CSRF value
  and expiry. No bearer or pasteable bootstrap secret crosses this route.
- The browser keeps `X-Hapa-CSRF` in page memory and sends it plus the exact
  `Origin` on every unsafe method. Reloading automatically resumes a valid
  cookie or creates a new session; it does not require operator input.
- Every stored mutation requires `Idempotency-Key` (1–128 letters, numbers,
  `.`, `_`, `:`, or `-`). Replaying the same operation/key returns the same event
  receipt with `idempotent: true`; reusing it for a different command is `409`.
- Non-storing POST projections still require same-origin CSRF in the browser,
  but do not require an `Idempotency-Key`; the browser does not send one because
  there is no mutation to replay.
- JSON bodies use `Content-Type: application/json`, are bounded to 512 KiB, and
  reject duplicate keys and non-finite numbers. Transfer-Encoding is rejected.
- Credentials are never accepted in the URL. Host and Origin must be the exact
  bound loopback origin. No CORS headers are emitted.

Success results contain `ok: true`. Denials use:

```json
{
  "ok": false,
  "error": {
    "code": "stable_machine_code",
    "message": "safe description",
    "status": 400
  }
}
```

An authorization failure detected before protected adapter/domain dispatch has
HTTP status `401` and the additional top-level field `"stage": "auth"`. That
typed marker is the only signal the browser accepts for its single automatic
startup/load reconnect and retry. Request, conflict, and domain failures do not
carry the marker, and unsafe mutations are not automatically replayed.

## Route inventory

The machine-readable equivalent is `GET /v1/routes` and is also embedded in
`GET /capabilities` as `routes`.

| Method | Path | Authority | Stored mutation | Runtime status |
|---|---|---|---:|---|
| GET | `/health` | public | no | available |
| POST | `/session/bootstrap` | exact first-party loopback metadata; no request body | session create or resume | available |
| GET | `/capabilities` | bearer or session | no | available |
| GET | `/v1/routes` | bearer or session | no | available |
| GET | `/v1/status` | bearer or session | no | available |
| GET | `/v1/readiness` | bearer or session | no | available |
| GET | `/v1/cards` | bearer or session | no | available |
| GET | `/v1/cards/{card}` | bearer or session | no | available |
| GET | `/v1/card-plane/status` | bearer or session | no | available; outer local delivery truth |
| GET | `/v1/card-plane/delivery-eligibility` | bearer or session | no | available; reviewer gate only, no token, network, or outbox access |
| GET | `/v1/card-plane/export` | bearer or session | no | available; deterministic offline package, no delivery |
| POST | `/v1/card-plane/stage` | bearer or session + CSRF | yes, except `dry_run` | available; dedicated local outbox, never sends |
| POST | `/v1/card-plane/acknowledge` | bearer or session + CSRF | yes, except `dry_run` | available; exact operator-attested receipt import only |
| GET | `/v1/sources` | bearer or session | no | available |
| GET | `/v1/graph/{card}` | bearer or session | no | available |
| GET | `/v1/profile` | bearer or session | no | available, local-private |
| POST | `/v1/profile/onboarding` | bearer or session + CSRF | yes | available, local-private |
| POST | `/v1/profile/consent` | bearer or session + CSRF | yes | available, local-private |
| GET | `/v1/progress` | bearer or session | no | available, local-private |
| GET | `/v1/recommendations/policy` | bearer or session | no | available; deterministic policy disclosure |
| POST | `/v1/recommendations/preview` | bearer or session + CSRF | no | available; computed, never stored |
| GET | `/v1/lessons/{lesson}` | bearer or session | no | available, local-private resume projection |
| POST | `/v1/lessons/start` | bearer or session + CSRF | yes | available |
| POST | `/v1/lessons/step` | bearer or session + CSRF | yes | available |
| POST | `/v1/lessons/complete` | bearer or session + CSRF | yes | available |
| POST | `/v1/practice` | bearer or session + CSRF | yes | available |
| GET | `/v1/learning-intelligence` | bearer or session | no | available; minimized status |
| POST | `/v1/learning-intelligence/consent` | bearer or session + CSRF | yes | available; local-private |
| POST | `/v1/learning-intelligence/aggregates/derive` | bearer or session + CSRF | yes | available; signed consented aggregate |
| POST | `/v1/learning-intelligence/aggregates/withdraw` | bearer or session + CSRF | yes | available; recalculates or invalidates |
| POST | `/v1/learning-intelligence/lesson-revisions/propose` | bearer or session + CSRF | yes | available; candidate only |
| POST | `/v1/learning-intelligence/lesson-revisions/review` | bearer or session + CSRF | yes | available; independent review |
| POST | `/v1/learning-intelligence/lesson-selection` | bearer or session + CSRF | no | available; baseline or later-learner candidate |
| POST | `/v1/trajectories/project` | bearer or session + CSRF | no | available, local-private |
| POST | `/v1/trajectories/hypotheses/propose` | bearer or session + CSRF | yes | available, local-private |
| POST | `/v1/trajectories/hypotheses/revise` | bearer or session + CSRF | yes | available, local-private |
| GET | `/v1/reviews` | bearer or session | no | available |
| GET | `/v1/contributions` | bearer or session | no | available, proposal-only |
| POST | `/v1/contributions/propose` | bearer or session + CSRF | yes | available |
| POST | `/v1/contributions/review` | bearer or session + CSRF | yes | available |
| GET | `/v1/governance/review-cases` | bearer or session | no | available; local-private append-only cases |
| POST | `/v1/governance/review-cases/open` | bearer or session + CSRF | yes, except `dry_run` | available; one deterministic case per exact target version |
| POST | `/v1/governance/review-cases/actions` | bearer or session + CSRF | yes, except `dry_run` | available; one of seven scoped actions |
| POST | `/v1/governance/curated-views/project` | bearer or session + CSRF | no | available; local projection, not consensus |
| GET | `/v1/lineage/conflicts` | bearer or session | no | available; plural conflict workbench |
| GET | `/v1/lineage/conflicts/{artifact_id}` | bearer or session | no | available; exact artifact detail |
| GET | `/v1/lineage/actions` | bearer or session | no | available; exact action/receipt custody |
| POST | `/v1/lineage/actions` | bearer or session + CSRF | yes | available; local-private action with projection CAS |
| POST | `/v1/lineage/publish` | bearer or session + CSRF | yes | available queue; push depends on sync runtime |
| GET | `/v1/lineage/trust` | bearer or session | no | available; local-private exact-key registry |
| POST | `/v1/lineage/trust` | bearer or session + CSRF | yes | available; exact-key trust CAS |
| GET | `/v1/events/verify` | bearer or session | no | available |
| GET | `/v1/interchange/export` | bearer or session | no | available |
| POST | `/v1/interchange/import/verify` | bearer or session + CSRF | no (`dry_run: true`) | available |
| GET | `/v1/sync/status` | bearer or session | no | diagnostic; dynamic runtime/custody truth |
| GET | `/v1/sync/doctor` | bearer or session | no | diagnostic; dynamic dependency truth |
| POST | `/v1/sync/init` | bearer or session + CSRF | yes | dynamic; origin declaration |
| POST | `/v1/sync/catalog` | bearer or session + CSRF | no | filter selection metadata only |
| POST | `/v1/sync/select` | bearer or session + CSRF | yes | dynamic; loopback sparse transfer |
| POST | `/v1/sync/append` | bearer or session + CSRF | yes | verified feed receipt; no SQLite ack |
| POST | `/v1/sync/verify` | bearer or session + CSRF | no | verify local feed blocks |
| POST | `/v1/sync/inspect` | bearer or session + CSRF | no | inspect authenticated local blocks |
| POST | `/v1/sync/push` | bearer or session + CSRF | yes | existing pending intent only |
| POST | `/v1/sync/pull` | bearer or session + CSRF | yes | transfer receipt is not publication ack |
| GET | `/v1/sync/recovery` | bearer or session | no | available; isolated local peer-cache projection |
| GET | `/v1/sync/snapshots` | bearer or session | no | available; retained local records |
| GET | `/v1/sync/snapshots/{digest}` | bearer or session | no | available; exact retained record |
| POST | `/v1/sync/snapshots/verify` | bearer or session + CSRF | yes | peer-cache verification only |
| POST | `/v1/sync/materialize` | bearer or session + CSRF | yes | peer-cache reconstruction state only |
| POST | `/v1/sync/recovery/retry` | bearer or session + CSRF | yes | records local retry; no network attempt |
| POST | `/v1/sync/recovery/rebase` | bearer or session + CSRF | yes | records exact local relation; no merge |
| POST | `/v1/sync/recovery/discard` | bearer or session + CSRF | yes | workflow state only; immutable bytes retained |
| GET | `/v1/backup/status` | bearer or session | no | available |
| POST | `/v1/backup/create` | bearer or session + CSRF | yes | available; explicit plaintext/private-data acknowledgement |
| POST | `/v1/backup/verify` | bearer or session + CSRF | no | available |
| POST | `/v1/backup/restore` | bearer or session + CSRF | no (`dry_run: true`) | available, live databases unchanged |
| GET | `/v1/data-foundation/status` | bearer or session | no | available; local corpus/custody/science truth |
| GET | `/v1/data-foundation/hybrid-projection` | bearer or session | no | available; pure append-only SQLite/Elasticsearch/Redis/Overwind boundary status |
| GET | `/v1/data-foundation/current-refresh` | bearer or session | no | available; pure read-only current-refresh custody and gate projection |
| GET | `/v1/data-foundation/source-locks` | bearer or session | no | available; pure source, rights, expiry, scope, and extractor-debt projection |
| GET | `/v1/data-foundation/current-refresh/jobs?limit=…` | bearer or session | no | available; bounded redacted durable-job summaries |
| GET | `/v1/data-foundation/current-refresh/jobs/{job_id}` | bearer or session | no | available; one redacted durable job and bounded transition history |
| POST | `/v1/data-foundation/current-refresh/jobs` | bearer or session + CSRF | yes, except `dry_run` | available; queues plan/fetch/build/verify, never activates |
| POST | `/v1/data-foundation/current-refresh/jobs/{job_id}/actions` | bearer or session + CSRF | yes, except `dry_run` | available; CAS cancel/resume/recover |
| GET | `/v1/data-foundation/wiktionary-acquisition` | bearer or session | no | available; redacted exact-lock byte-custody and readiness truth |
| GET | `/v1/data-foundation/wiktionary-acquisition/jobs?limit=…` | bearer or session | no | available; bounded redacted acquisition-job summaries |
| GET | `/v1/data-foundation/wiktionary-acquisition/jobs/{job_id}` | bearer or session | no | available; one redacted job and bounded transitions |
| POST | `/v1/data-foundation/wiktionary-acquisition/jobs` | bearer or session + CSRF | yes, except `dry_run` | available; queues plan/acquire/verify, never extracts |
| POST | `/v1/data-foundation/wiktionary-acquisition/jobs/{job_id}/actions` | bearer or session + CSRF | yes, except `dry_run` | available; CAS cancel/resume/recover |
| GET | `/v1/data-foundation/catalog` | bearer or session | no | available; validated, minimized source metadata |
| GET | `/v1/data-foundation/jobs?limit=…` | bearer or session | no | available; bounded redacted summaries |
| GET | `/v1/lexicon/search?q=…&language=…` | bearer or session | no | available; bounded local exact/prefix query |
| GET | `/v1/opportunities` | bearer or session | no | available; bounded candidate-only list |
| GET | `/v1/opportunities/{id}` | bearer or session | no | available; evidence/value/private-triage-safe detail |
| POST | `/v1/opportunities/discover` | bearer or session + CSRF | yes, except `dry_run` | available; production source debt is not a gap claim |
| POST | `/v1/opportunities/rank` | bearer or session + CSRF | no | available; deterministic projection only |
| POST | `/v1/opportunities/{id}/triage` | bearer or session + CSRF | yes, except `dry_run` | available; append-only local-private/export-never |
| POST | `/v1/opportunities/{id}/mark` | bearer or session + CSRF | yes, except `dry_run` | available; candidate marker only |
| POST | `/v1/opportunities/{id}/draft` | bearer or session + CSRF | yes, except `dry_run` | available; proposal artifacts only |
| POST | `/v1/full-data-backup/create` | bearer or session + CSRF | yes, except `dry_run` | available; service-selected destination by backup ID |
| POST | `/v1/full-data-backup/verify` | bearer or session + CSRF | no | available; offline verification by backup ID |
| GET | `/v1/server/status` | bearer or session | no | exact live process instance |
| POST | `/v1/server/bootstrap` | bearer or session + CSRF | no | automatic same-origin session readiness; no secret returned |
| POST | `/v1/server/stop` | bearer or session + CSRF | no (runtime lifecycle effect) | graceful stop for exact instance ID |

`{card}` accepts a candidate code (`C01`), native UUID, or encoded global Card
ID. Compatibility aliases such as `/v1/learner/profile`, `/v1/export/jsonld`,
and singular `/v1/lesson/*` resolve to the same service operations; the table
above is the canonical contract.

## Data-foundation and opportunity contract

The data-foundation routes are local-only. They accept no URL, raw upload, or
caller-selected filesystem path. WikiDict is a pinned historical title-
alignment source, not lexical equivalence. Status and catalog responses expose
historical/current, partial, stale, quarantined, and uncalibrated states.
Current acquisition requires a live, unexpired capacity receipt; an adapter
cannot weaken that gate. `GET /v1/data-foundation/hybrid-projection` is a pure
read of owner-local append-only runtime receipts. It does not open an
Elasticsearch or Redis socket, initialize writable stores, mutate an alias,
route a search, or deliver a Card. Its authority block always names Hapa
Language SQLite as canonical; Elasticsearch is shadow-only, Redis is
disposable contract-only acceleration, and Overwind is restricted to reviewed
Card events. An invalid receipt inventory is quarantined rather than inferred
healthy. The same projection is embedded in Data Foundation status for the
browser. The status response exposes
`volume_total_bytes`, `immediately_free_bytes`, optional
`important_usage_available_bytes`, optional `estimated_reclaimable_bytes`,
`build_peak_bytes`, `untouched_reserve_bytes`, `measured_at`, `expires_at`, and
the immutable receipt digest. A dated failed receipt remains audit evidence but
does not remain a current blocker after expiry. Optional macOS capacity is never
fabricated; unavailable providers fall back to the conservative immediately-
free gate.

Full-data backup create uses a separate closed large-foundation policy: a
256 GiB logical inventory ceiling and 64 GiB untouched reserve. Dry-run output
reports both values and explicitly says that live free space has not yet been
measured. A real create inventories logical bytes, measures the destination
volume independently, and records a typed rejection reason if either gate
fails before staging. The API accepts no caller override for these bounds.

Wiktionary acquisition status deliberately reports receipt presence and
current length without a current content rehash, so its `cohort_sealed` field
remains conservative even when a receipt exists. Durable `acquire` completion
does not use that field: it consumes the canonical deep seal return. Successful
`acquire` closure and `verify` job results each expose a closed,
digest-bound `deep_verification` object with 18-member/six-relation counts,
cohort, inventory, and ordered relation-receipt digests, current-byte rehash,
publisher-metadata and XML semantic revalidation, post-publication receipt
revalidation, and an evidence SHA-256. The evidence also binds the canonical
production lock ID, schema, and `LOCK_SHA256`, `synthetic: false`, every
production receipt schema, exact production byte/count closure, and the
matching `wiktionary-acquisition` vault identity. Any mismatch fails the worker
or atomically removes completion, deep truth, verified counts, and custody
digests from the public result. Fixture receipts can never satisfy this bundle.
These results still claim no extraction,
queryability, backup, promotion, Card creation, or teaching acceptance.

`GET /v1/data-foundation/current-refresh` is the non-measuring inspection
surface for the pinned `20260701` refresh. It does not run a capacity
preflight, append a receipt, create a directory, repair lineage, use the
network, acquire bytes, build, activate, or roll back. Its response reports:

- the latest immutable capacity receipt and whether it is `live`, `expired`,
  `not_yet_valid`, `wrong_target`, or `missing`;
- exact verified, partial, missing, downloaded, and remaining byte progress
  across the locked 24 acquisition records;
- production, synthetic, and unsealed staged-snapshot inventory;
- the verified active and previous lineage pointer state; and
- closed acquisition, build, activation, and rollback gates with reason codes.

Verified acquisition objects are rehashed locally with SHA-1 and SHA-256.
Staged-snapshot inventory validates the receipt, content-addressed directory,
and database byte size, but does not deep-hash the potentially large SQLite
database on this status read; the response states that claim limit explicitly.
Therefore a staged or active-pointer match never satisfies the build,
activation, rollback, or production-current-coverage claim: those gates retain
an explicit deep-verification reason code. Capacity actionability is bound to
both the measured state-root path and filesystem device, so a valid receipt
copied or restored elsewhere becomes nonactionable `wrong_target` evidence.
Unsafe paths, malformed or conflicting receipts, object drift, and invalid
lineage proofs fail closed. This GET route exposes no mutation control and does
not claim lexical equivalence, current production coverage without a bound
active pointer, or teaching acceptance.

`GET /v1/data-foundation/source-locks` validates the exact committed
six-edition, 18-artifact Wiktionary lock, 33-member mutable Tatoeba lock, and
Wiktextract toolchain lock.
It is network-free and read-only. The response exposes exact lock digests,
artifact/relation and byte totals, exact per-edition dumpstatus jobs, the
separate siteinfo2 recommendation, rights planes, typed debts, Tatoeba expiry state, and
the pinned extractor commits. It never acquires production corpus bytes,
records Human authority, renews a mutable cohort, or starts extraction.
Wiktextract fixture eligibility reflects an exact offline runtime, wheelhouse,
six-edition golden proof, exact public-domain English vocabulary, a tiny
single-controller full-dump proof, and an enforced recursive fixture
RSS/output/deadline envelope. The projection exposes that fixture-only
enforcement and its exact RSS cap; production eligibility remains false while
same-XML dependency closure, dated siteinfo companions, the Commons sound-file
redirect map (or a governed audio exclusion), backup, streaming canonicalization,
and scale/memory evidence remain open. See
[independent source locks](INDEPENDENT_SOURCE_LOCKS.md).

### Durable current-refresh jobs

The job routes are a separate mutation boundary; they do not change the pure
`GET /v1/data-foundation/current-refresh` contract. A submit body is closed to:

```json
{
  "operation": "fetch",
  "expected_state": "absent",
  "expected_version": 0,
  "network_authority": "allow_exact_wikimedia_https",
  "dry_run": false
}
```

`operation` is one of `plan`, `fetch`, `build`, or `verify`. Only `fetch`
accepts `allow_exact_wikimedia_https`; every other operation requires `none`.
The authority selects only the exact URLs and digests in the locked manifest:
callers cannot supply a URL, path, redirect, mirror, or filename. A non-dry
submit requires `Idempotency-Key`, appends `requested` and `queued` events
before returning `202`, and derives a stable opaque job ID from that key without
storing or returning the raw key. A duplicate exact request returns the same
acknowledged event receipt even if the worker has since advanced the job; key
reuse for another command anywhere in this ledger is `idempotency_conflict`.

An action body is closed to:

```json
{
  "action": "cancel",
  "expected_state": "running",
  "expected_version": 7,
  "dry_run": false
}
```

`action` is `cancel`, `resume`, or `recover`. The expected state and exact job
version are mandatory compare-and-set inputs. Dry runs validate the same
transition and lease rules without appending and do not require an idempotency
header; stored actions do. Responses expose typed states including
`requested`, `queued`, `running`, `partial`, `cancelling`, `cancelled`,
`blocked`, `failed`, `interrupted`, `recovered`, and `complete`.

Each event is an owner-only immutable file in one sequence- and hash-verified
ledger. It is fsynced and renamed before acknowledgement. A global worker lock
serializes phases across processes; each claimed job also has a renewable
lease. On restart, an existing ledger starts the background worker and an
expired `running` lease is recorded as `interrupted` and then `recovered`
before work resumes. Live leases reject competing recovery. Capacity is
measured again before every worker phase and every bounded fetch chunk; a stale
or failed required gate becomes a typed `blocked` job before backend execution.

The request thread never owns the long operation. The API returns after durable
enqueue and the service worker continues independently. Fetch is chunked and
cooperatively cancellable between chunks. The current SQLite build is one
integrity-bound phase, so a cancellation received during that phase is applied
at its next safe boundary. No job performs activation, pointer changes,
rollback, lineage repair, or teaching acceptance.

List limits are 1–100. Public job projections use closed allowlists, bound
transition history, local-private/export-never labels, and omit worker IDs,
filesystem paths, raw exception text, request keys, tokens, and private
receipts. Browser calls use the automatic session and page-memory CSRF contract;
bearer clients receive the same JSON model.

### Exact core-six Wiktionary acquisition

`GET /v1/data-foundation/wiktionary-acquisition` is a network-free,
non-mutating projection of the exact `20260701` 18-member source lock. It
reports artifact and six-relation receipt-present/partial/quarantined/missing
state, a retained-byte lower bound across 169,059 metadata bytes and
2,161,677,694 XML bytes (2,161,846,753 bytes total), atomic inventory/cohort
receipt presence, rights, and every readiness blocker. Status checks canonical
receipts and current lengths but does not rehash or reparse the full cohort, so
it never labels receipt presence as current verified integrity. The explicit
`verify` worker owns that deep pass, and acquire/verify jobs cannot enter the
`complete` state without the exact production deep-evidence bundle. Dump custody
always remains unextracted, non-queryable, unbacked-up, promotion-ineligible,
and not accepted for teaching.

The separate job submit accepts only this closed body:

```json
{
  "operation": "acquire",
  "expected_state": "absent",
  "expected_version": 0,
  "network_authority": "allow_exact_locked_wikimedia_https",
  "dry_run": false
}
```

`operation` is `plan`, `acquire`, or `verify`; only `acquire` accepts network
authority. Callers cannot supply a URL, path, filename, mirror, `latest` alias,
redirect, checksum, member, or byte-chunk setting. Acquisition streams bounded
metadata as exact non-resumable objects and streams XML into an owner-only
partial. XML resume replays hashes and binds ETag plus Last-Modified with
If-Range. Offline revalidation parses dumpstatus and the SHA-1 manifest,
verifies bzip2/XML integrity, and quarantines permanent failures. An 18-of-18
inventory/cohort plus six relation receipts is atomic under a cohort-wide
exclusive lock and final all-member deep revalidation. Production accepts only
the exact canonical source-lock digest with `synthetic: false`; fixture lock
and receipt schemas live in a separate root. Jobs use the same immutable hash-chain,
idempotency, compare-and-set control, lease, cancellation, and recovery model
described above. See [exact core-six Wiktionary acquisition](WIKTIONARY_ACQUISITION.md).

`GET /v1/lexicon/search` requires `q` and `language`. Optional fields are
`target_language`, `match=exact|prefix`, `limit` (1–100), and the opaque query-
bound `cursor`. `GET /v1/opportunities` accepts optional directed-pair, truth,
review, triage, limit, and cursor filters. Unknown or duplicate query fields, a
cursor from another query, and over-limit requests fail closed. Job lists
return summaries only: submitted bodies and operation results are redacted.

Discovery accepts only `max_source_senses_per_language` (1–50), `offline:
true`, and optional `dry_run`. The present production evidence catalog lacks
the independent lexical-sense and monolingual-usage closure needed for
linguistic claims, so a run returns 30 typed `resource_gap` directions and zero
promoted candidates. Synthetic fixtures are never admitted through this
surface. Ranking accepts at most 500 closed score inputs and returns the
disclosed integer policy, ranking receipt, and triage projection. A dry run is
non-storing; `dry_run: false` preserves each complete validated score receipt
in the immutable corpus score ledger so later compact UI/CLI commands never
have to reconstruct or trust a summary score.

Triage requires an exact `expected_version`, UTC `occurred_at`, local actor,
closed action/reason/evidence fields, and `Idempotency-Key`. Its authority is
the append-only private event ledger; the corpus row is a rebuildable current
view with `privacy_class: local_private` and `export_class: never`.

Mark and draft have two mutually exclusive request forms. The exact-packet
form supplies `value_score`, optional `triage_action`, and `content`. The
compact same-machine form resolves the immutable current full score and the
candidate's stored `hapa.language.card-forge-content` packet. Compact mark
accepts `actor_id`, `expected_version`, `reason_code`, and `evidence_ids`; it
appends `mark_card_candidate` only after every non-action forge gate passes.
Compact draft accepts the exact latest `marker_receipt_id` and optional closed
`content_inputs`. A refinement that changes the marker-bound packet fails with
`marker_receipt_stale` and must be marked again. Neither form fabricates
missing content. Both always remain candidate-only, not accepted for teaching,
not published, and without a publication side effect. A draft is a proposal
bundle, never an authoritative Card.

Full-data backup commands name only a portable `backup_id`. The service derives
the destination outside live state. Create also accepts the closed
`storage_intent`, `copy_strategy`, `source_offline`, `offline: true`, and
`dry_run` fields. Restore remains an offline operator workflow and is not added
to this live route family. Same-device copies explicitly do not claim device-
loss protection.

## Universal Card-plane adapter

The Card-plane routes have no live Anvil or Overwind delivery action.
`delivery-eligibility` reads the committed Card catalog only. For the current
ten candidates it returns `status: blocked`, `reason_code: review_required`,
`eligible_event_count: 0`, `network_attempted: false`, `token_loaded: false`,
and `outbox_mutated: false`. It cannot promote staging or inference into review.
`export` returns
`{"ok":true,"truth_state":...,"export":<package>}`. `stage` accepts only an
optional boolean `dry_run`; a real stage requires `Idempotency-Key`. The result
embeds the same validated offline package and explicitly reports
`live_mutation: false`. `acknowledge` accepts exactly:

```json
{"receipt":{"schema":"hapa.card.ingress-response.v1","ok":true,"outcome":"accepted","event_id":"…","card_id":"…","revision":1,"origin_ack":{"node":"hapa-language-node","sequence":1},"overwind_watermark":1,"ledger_position":1,"receipt_id":"receipt:…","event_digest":"sha256:…","durable":true,"authoritative_backend":"postgres","http_status":201}}
```

The compact canonical `idempotent_duplicate` result is also accepted with its
exact outcome field set and `http_status: 200`. Unknown/missing fields,
`durable` other than JSON `true`, a non-Postgres backend, or any event/Card/
revision/receipt/ledger/digest/origin/watermark/status mismatch is quarantined
and cannot acknowledge. Inner envelope `timestamps.acknowledged_at` is schema
normalization only; only the separate stored receipt advances outer truth.
The offline importer does not verify a signature, trusted transport, or live
Postgres commit. `acknowledged` means the operator imported an exact object
declaring durable Postgres acceptance; producer authenticity remains unverified.
See [CARD_PLANE.md](CARD_PLANE.md).

## Offline recovery center

The eight `/v1/sync/recovery`, `/v1/sync/snapshots*`, and
`/v1/sync/materialize` routes are adapters over the isolated
`RecoveryCenter`. Reads validate retained content-addressed bytes and never
start the sync runtime. Commands require `replica_id`, the returned
`replica_current_version` as `expected_replica_version`, exact digest or prior
operation references, and the request's `Idempotency-Key`. A body field cannot
replace or override that header.

The five workflow commands do not increment `replica_current_version`; only a
new snapshot commit advances that head. Same-head rebase commands are
serialized, both exact receipts may commit, and the source's mutable target
pointer reflects the transaction that committed last. The target's
non-discarded state is rechecked inside that transaction. This workflow pointer
is not last-write-wins content or cultural truth.

The service supplies only resident availability from the sync doctor. Network,
peer reachability, publication intent, and peer acknowledgement remain
independently `unknown`; browser online state is not evidence for any of them.
An unavailable sync runtime therefore does not make local recovery unavailable.
Remote ingestion is not exposed because the resident cannot yet bind an exact
peer signing key to the snapshot verifier.

Recovery failures use the closed `hapa.language.recovery-error.v1` payload,
which includes explicit false external effects. Invalid contracts map to 400,
missing snapshots/operations to 404, compare-and-swap and workflow conflicts to
409, and unsafe/corrupt peer-cache storage to 503. See
[OFFLINE_RECOVERY.md](OFFLINE_RECOVERY.md) for the state and truth contract.

Recovery status/list and per-replica target lists are unpaginated in Stage 3.
There is no cursor or limit parameter, so response size grows with the retained
local cache. This is a bounded single-operator prototype contract, not an
unbounded or shared-service scale claim.

## Artifact lineage workbench

`GET /v1/lineage/conflicts` returns
`hapa.language.lineage-workbench.v1`. Its `projection_digest` is the compare-and-
set token for the next action. `status` is `empty`, `ready`, `conflicted`, or
`partial`; conflicts remain plural and never select a linguistic or cultural
winner. `custody_summary` separately counts `local_private`,
`local_unacknowledged`, and `acknowledged`. Its `peer_observed` member is a
reserved zero in the 0.1 resident workbench, and
`peer_observation_status: not_materialized_by_resident_workbench` makes that
limit machine-visible. Phase A reconstruction accepts explicit verified peer
observations, but the resident service does not claim automatic replica
discovery. Available committed ArtifactRefs are returned so a caller can name
an exact immutable input. Detail and action-list responses use the same
projection digest and custody records.

Create an action with `Idempotency-Key`:

```json
{
  "schema_version": "hapa.language.lineage-action-command.v1",
  "action": "fork",
  "actor_id": "actor:local-curator",
  "card_id": "hapa://hapa.language/card_manifest/…",
  "card_version": "1.0.0",
  "inputs": [
    {
      "artifact_kind": "claim",
      "artifact_id": "hapa://hapa.language/claim/…",
      "version": "1.0.0",
      "digest": "64-lowercase-hex"
    }
  ],
  "result": {
    "artifact_kind": "claim",
    "artifact_id": "urn:hapa:language:claim-branch:…",
    "version": "1.0.0",
    "digest": "64-lowercase-hex"
  },
  "scope": null,
  "evidence_refs": [],
  "governance_ref": null,
  "presentation": null,
  "expected_projection_digest": "64-lowercase-hex"
}
```

The action enum is `fork`, `cite`, `compatible_merge`, `supersede`, and
`retract`. `compatible_merge` maps only to `merge/presentation_mvr`, requires
one or more typed presentation fields (`card_form`, `density`,
`collapsed_sections`, or `media_visibility`), requires at least two inputs, and
forbids a result. It cannot merge Claim content, evidence, scope, authority, or
any other epistemic field. The core derives the action ID, exact local signing
key, time, expected heads, canonical request digest, inverse declaration, and
receipt. Citations and evidence must resolve inside the selected Card's exact
Claim/Source closure.

The response record contains the exact Phase A `action` and `receipt`, private
object `version`, `public_event_id`, `custody_state`, and publication object.
Action creation returns `local_private`. Queue or push it with another
idempotent command:

```json
{
  "action_id": "urn:hapa:language:lineage-action:…",
  "expected_version": 1,
  "mode": "queue",
  "audience": "public",
  "license": "CC-BY-4.0",
  "identity_mode": "signed_origin"
}
```

The last three policy fields default to the exact values shown. `queue` creates
only a signed receipt-only public event and durable outbox intent, returning
`local_unacknowledged`. `push` uses the existing Hypercore publication path and
returns `acknowledged` only after the exact event ID/digest receipt is verified
and recorded. A failed push leaves the truthful queued state. Crash recovery
reconciles the deterministic event ID from the receipt digest, so a committed
outbox can never be mislabeled private merely because its pointer update was
interrupted.

Exact signing-key trust is local-private:

```json
{
  "key_id": "peer:exact-signing-key",
  "state": "trusted",
  "reason_code": "manual_review",
  "expected_version": 0
}
```

`state` is `trusted` or `blocked`; absence means `unknown` and quarantined.
Trust does not attach to actor aliases or feed names and does not certify
cultural authority. Stable conflict responses include `stale_projection`,
`stale_version`, `idempotency_conflict`, `lineage_reference_outside_card`,
`lineage_evidence_outside_card`, `inactive_lineage_head`, and
`terminal_origin_denied`; unsafe input is never echoed.

## Recommendation policy and preview

`GET /v1/recommendations/policy` returns the policy version and digest, exact
twelve-factor order, fixed obligation lanes, weight bounds, neutral/full-
uncertainty rule, integer arithmetic, stable tie-break, persistence statement,
and excluded input classes. It is a disclosure endpoint, not learner state.

`POST /v1/recommendations/preview` accepts exactly this body shape:

```json
{
  "schema_version": "hapa.language.recommendation-request.v1",
  "learner_id": "learner:local",
  "as_of": "2026-07-15T12:00:00Z",
  "limit": 3,
  "weights": {
    "compositional_leverage": 2.0
  },
  "dry_run": true
}
```

`as_of` is required and canonical UTC, `limit` is an integer from 1 through
10, every supplied weight is from 0 through 2, and unknown fields are rejected.
The response preserves server order and includes the effective weights,
`R/M/E/T` obligation trace, per-factor value/uncertainty/effective value,
supported known-language bridge context, display-only lesson selection,
snapshot/policy/projection digests, and `live_history_unchanged: true`. It never
returns raw attempts, transcripts, private evidence payloads, aggregate cohort
inputs, or a teaching-effectiveness claim. Bounded hypothesis/evidence trace
identifiers may appear only in the authenticated local API/CLI projection; the
browser drops them from its allowlisted state. See
[RECOMMENDATIONS.md](RECOMMENDATIONS.md) for the ordering and closure contract.

## Mutation receipts and custody

Lesson, practice, and contribution commands append to the private SQLite event
chain and update disposable projections. A receipt names the immutable event:

```json
{
  "ok": true,
  "receipt": {
    "accepted": true,
    "digest": "sha256 digest",
    "event_id": "urn:hapa:language:event:...",
    "idempotent": false,
    "operation": "lesson.started",
    "partition": "private"
  },
  "lesson": {
    "status": "active",
    "truth_state": "candidate_not_accepted_for_teaching",
    "version": 1
  }
}
```

Practice evidence, learner progress, and review schedules remain private and
`export_class: never`. A contribution is a minimized proposal. Independent
review may produce `reviewed_candidate`; it never sets
`accepted_for_teaching`. Authors cannot accept their own proposals.

Governance cases are also `local_private` with `export_class: never`. Open a
case with exact `target_kind`, stable `target_id`, committed `target_version`,
and `opened_by`. Append actions with the returned `review_case_id`,
`resume.expected_version`, and a complete action command. The action contains
its own `previous_action_id`, full eight-field decision scope, declared actor
roles/authority, evidence references, dissent, and explicit resolution IDs.
The service persists one immutable header followed by one action per event; it
rebuilds the ordered case from history, so replaying an old idempotency key
returns that action's original prefix rather than today's head.

Evidence is checked against the declared lane. `linguistic_cultural` accepts
committed source/Claim references and eligible rights records;
`pedagogical_effectiveness` accepts only minimized public aggregate/review
evidence; `rights_provenance` accepts registered license/permitted-use markers.
For these application routes, those bounded adapter codes occupy
`actor.declared_authority.review_domain`; the UI labels the field “Evidence
lane.” The underlying reusable governance contract still permits descriptive
review domains outside this adapter.
Claim validation attestations and teaching acceptance require the
`linguistic_cultural` lane; a pedagogical lane cannot manufacture a community,
expert, or corpus validation facet. Only the latest current eligible public
aggregate/review event and its current aggregate identity are registered;
historical, invalidated, withdrawn, stale, or rejected versions are not.
Private learner or practice events are never eligible review evidence. A
curated view keeps competing Claims and dissent visible and labels its authority
`local_curated_projection_not_consensus`; it does not rewrite committed Claims
or infer teaching acceptance. Governance open/action requests may add
`"dry_run": true`; API and CLI return the same redacted plan without requiring
an idempotency key or changing live history. See [GOVERNANCE.md](GOVERNANCE.md).

`POST /v1/practice` records the strict private
`hapa.language.practice-evidence.v2` contract or appends an exact one-time
learning-credit reversal. The server validates Card/lesson/learner references,
derives credit only from bounded credit-eligible local attestations, and omits raw
`private_evidence` from responses. `GET /v1/progress` rebuilds a Character Sheet
with separate recognition, production, conceptual-interpretation, and
confidence dimensions plus uncertainty, trajectory, form/concept errors, and
reversible learning totals. See [PRACTICE_EVIDENCE.md](PRACTICE_EVIDENCE.md) for
the request, receipt, reversal, and custody contracts.
Receipt truth labels explicitly state `independent_verification: false` and
`pedagogical_proof: false`; a source enum is not an authenticated observer.

Learning-intelligence mutations require both loopback authorization and an
explicit role/scope authority object labelled `status: declared_not_verified`;
the client-declared actor and role are not credential-verified. Only strict v2 practice from at least five
distinct, separately consented learners on the same Card and lesson version can
produce a signed public aggregate. Withdrawal deterministically recalculates or
publishes a metric-free invalidation. Lesson revision is teaching-only,
independently reviewed, baseline-preserving, and eligible for later learners
only. `dry_run: true` uses copied ledgers and the same service transition without
requiring `Idempotency-Key`. See
[LEARNING_INTELLIGENCE.md](LEARNING_INTELLIGENCE.md) for schemas, truth labels,
withdrawal behavior, and the privacy/adaptation test matrix.

Transfer trajectories are profile-bound private projections over strict
practice records sharing learner and global Card identity, including evidence
from later lessons. `POST /v1/trajectories/project` does not store state and does
not require an idempotency key. Proposal and revision do store append-only
private chain events and require one. Send `dry_run: true` to either mutation to
validate the exact transition against copied ledgers without requiring a key or
changing live history; a supplied key is still validated and makes the planned
hypothesis ID deterministic.

A proposal explicitly includes `lesson_id`, using `null` for cross-session
scope, plus coded concept, statement, known-language pattern, confidence, and
evidence IDs. A revision names the immediate `revision_of` head and a positive
`expected_version`; stale or competing revisions fail closed. Target language
must be a concrete language code declared by the Card. It may be omitted only
when the Card has exactly one non-`und` language. Saved profile languages are
the authority, no pivot language is inferred, and raw practice/private evidence
never appears in a trajectory response. See
[TRANSFER_TRAJECTORIES.md](TRANSFER_TRAJECTORIES.md) for the full epistemic,
retention, and lineage contract.

New lessons use the canonical nine-stage scene-first sequence documented in
[LESSON_ENGINE.md](LESSON_ENGINE.md). `GET /v1/lessons/{lesson}` returns the
saved private projection plus a resume cursor. A step may include the bounded
`observation` object; omitted evidence records a gap. Completion requires all
nine stages and schedules delayed review without claiming mastery.

JSON-LD export is a read-only projection. Import currently supports verification
only and requires `dry_run: true`; it never mutates storage. Sync runtime truth
comes from the pinned Node/Hypercore doctor, not script presence alone. Origin
`push` loads an exact signed public event and existing pending intent from
SQLite, verifies the returned append block, and only then records the immutable
acknowledgement. `append` does not record that SQLite acknowledgement, and
`select`/`pull` transfer receipts never count as origin publication. The 0.1
network boundary permits only literal loopback peers.

Mutating sync routes use a persisted idempotency-key/request-digest rule:
same-key/different-command is `409`, while retry preserves the feed key and
receipt. `dry_run: true` on init/select/append/push/pull performs shared-core
validation without feed, replica, or custody mutation. API and JSON CLI are
wired, while the browser has no peer-sync controls. Capability output reports
that browser UI limitation separately. Catalog filtering is implemented, but
catalog publication remains unavailable pending typed signing/outbox/receipt
orchestration.

The source checkout contains the tested sidecar and locked Node dependencies.
The wheel packages the sidecar sources, manifest, and exact lockfile under its
closed asset tree, but deliberately excludes platform-specific `node_modules`.
An installed wheel therefore reports peer sync `unavailable` until the pinned
Hypercore dependencies are installed beside those packaged sources; source
presence alone never counts as peer availability or acknowledgement.

The backup adapter is available through the same service used by the CLI.
Creation requires `acknowledge_private_plaintext: true` and an
`Idempotency-Key`; replaying the same command returns the original path and an
idempotent receipt. Verify and restore-dry-run return the same verification
shape in both adapters. A live HTTP process never replaces its own databases:
`POST /v1/backup/restore` requires `dry_run: true` and reports
`live_databases_unchanged`. Backup capability and route status are runtime
truth: an unsafe managed backup root makes them report `unavailable` even
though the authenticated status endpoint remains reachable to explain why.
Owner-selected destinations are normalized to resolved paths, and dry-run
checks structural eligibility without writing.
