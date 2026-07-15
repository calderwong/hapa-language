# Hapa Language offline recovery release audit

Date: 2026-07-15
Board card: `hlang-offline-recovery-ui`
Repository: `/Users/calderwong/Desktop/hapa-language`
Evidence classes: `verified_fixture`, `verified_runtime`, `bounded_assumption`
Status: Stage 3 service/API/CLI/browser recovery gate green

## Outcome

Hapa Language now has one deterministic, protected recovery center for retained
peer snapshots. The same `RecoveryCenter` projection and command builders serve
the service, loopback API, JSON CLI, and same-origin Neoblade workbench. Local
recovery remains available when the optional sync runtime is unavailable.

The release is intentionally recovery, not discovery or synchronization. It
validates and annotates immutable peer-cache bytes already present below the
selected state root. It does not initialize a peer runtime, discover a peer,
transfer a feed, insert peer bytes into the learner/public event ledgers,
publish, or claim acknowledgement.

## Boundary and truth review

- `HapaLanguageService` owns one `PeerSnapshotStore(state_root)` and one
  `RecoveryCenter(peer_snapshot_store)`. The center has no event storage,
  recommendation engine, sync runtime, signer, or publication outbox.
- Reads revalidate canonical content-addressed bytes and deterministic snapshot
  analysis. Status/detail reads are byte-for-byte nonmutating.
- Records carry the exact snapshot digest, replica version, current replica CAS
  version, all underlying conditions, and exact gap/media/head/rebase labels.
- Network, resident, peer reachability, publication intent, and peer
  acknowledgement remain independent. The adapter supplies only resident
  availability from sync doctor; all unsupported facts remain `unknown`.
- Browser `navigator.onLine` is not authority for recovery, peer custody,
  publication, acknowledgement, or the lineage push path.
- Verify, materialize, retry, rebase, and discard mutate only append-only local
  peer-cache workflow. Retry makes no network attempt; rebase is not a merge;
  discard retains immutable bytes.
- Compare-and-swap uses the returned `replica_current_version`. A stale command
  emits the closed minimized error and requires an exact refresh. Workflow
  commands do not advance the head; only a new snapshot commit does.
- Rebase target liveness is enforced inside the store's exclusive transaction.
  A deterministic discard interleaving proves that no stale target check can
  record a rebase, consume its idempotency key, or change its source pointer.
- API idempotency authority comes only from `Idempotency-Key`. The request body
  cannot override it. Browser keys are stable SHA-256 values derived from the
  canonical command; CLI/API callers supply their keys explicitly.

## Surface review

| Surface | Release result |
| --- | --- |
| Service | Protected status/list/detail, dry-run plan, exact dispatch, closed error mapping |
| API | Three GET and five POST routes; bearer/session/CSRF/idempotency contract preserved |
| CLI | `sync recovery` status/list/show/verify/materialize/retry/rebase/discard parity |
| Browser | Five independent fact indicators, retained list, exact detail, commands, stale gate, discard confirmation |
| Schemas | Closed Draft 2020-12 context, record, status, command, dispatch, and error contracts |
| Docs | API, CLI, architecture, and full offline-recovery operating contract updated |

The browser keeps loading, empty, unavailable/unauthorized, partial, conflict,
stale, and actionable states distinct. Snapshot selection is keyboard
operable. On narrow layouts it reveals and focuses the chosen detail, while
reduced-motion and forced-colors rules retain usable state and focus cues. A
stale refresh preserves selection only when the exact digest and snapshot
version still match, and it clears any previous rebase-target choice.

## Frozen automated evidence

| Command | Result |
| --- | --- |
| Recovery/store/API/CLI/UI/verification focused matrix | **77 tests passed** in **20.503 s** |
| `node --check web/app.js` | exit 0 |
| `git diff --check` | exit 0 |

The focused matrix comprised `tests.test_recovery_center`,
`tests.test_peer_snapshots`, `tests.test_recovery_integration`,
`tests.test_api_contract`, `tests.test_cli`, `tests.test_sync_surfaces`,
`tests.test_conflict_ui`, `tests.test_ui_static`,
`tests.test_verification_surfaces`, and `tests.test_verification_schemas`.
It exercised real temporary state roots and loopback API requests where the
contract requires them; no ambient peer cache was treated as fixture evidence.

## Residual boundary

Remote snapshot ingestion remains deliberately unavailable. The current
resident has no proven binding from an exact peer signing key to the snapshot
verifier, so this release does not add an upload, pull, or discovery shortcut.
A future adapter must verify that binding, commit a new versioned snapshot with
replica CAS, refresh independently sourced context facts, and then re-read the
same recovery projection.

The browser contract is covered by executable model, DOM/static, accessibility,
and syntax gates. A live signed remote-ingestion walkthrough is not claimed
because that capability is outside this release boundary.

Status/list and per-replica rebase-target responses are unpaginated and grow
with retained local snapshots. Concurrent otherwise-valid same-head rebases
are serialized and preserve both operation receipts; the mutable workflow
pointer reflects the last committed transaction. Neither behavior is described
as content convergence or cultural truth.

## Release files

- `hapa_language/recovery.py`
- `hapa_language/peer_snapshots.py`
- `hapa_language/service.py`
- `hapa_language/api.py`
- `hapa_language/cli.py`
- `schemas/recovery-record.schema.json`
- `web/index.html`
- `web/app.js`
- `web/styles.css`
- `tests/test_recovery_integration.py`
- `tests/test_recovery_center.py`
- `tests/test_verification_surfaces.py`
- `tests/test_conflict_ui.py`
- `docs/OFFLINE_RECOVERY.md`
- `docs/API.md`
- `docs/CLI.md`
- `docs/ARCHITECTURE.md`
- `docs/README.md`
