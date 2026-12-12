# Feature parity

Status: verified with declared surface exceptions for Prototype 0.1  
Reviewed: 2026-07-15  
Owner: `hapa-language-node`

Hapa Language has one application core. The loopback API and JSON CLI expose
the same 78 advertised HTTP operations through an exhaustive route-to-command
map. The CLI has 82 leaf commands because it also owns lifecycle and diagnostic
wrappers. Browser parity is scoped to the learner, curator, lineage, recovery,
and documentation workbenches actually shipped; this matrix does not turn an
absent browser control into a hidden promise.

## Status vocabulary

- `verified`: the declared surface calls the shared core and has deterministic
  verification.
- `verified_bounded`: the surface works inside the named runtime, custody, or
  safety boundary.
- `intentionally_not_exposed`: the surface is absent and its absence is part of
  the contract, not an implied implementation.
- `adapter_specific`: the adapter reaches equivalent authority or state through
  a protocol-appropriate exchange rather than copying another adapter.

## Matrix

| Feature | Core owner | API | CLI | Browser | Custody | Degraded or absent truth | Evidence |
| --- | --- | --- | --- | --- | --- | --- | --- |
| Identity, health, readiness, capabilities, routes | service | `verified` | `verified` | `verified_bounded` status and capability gate; no route dump | public health; protected diagnostics | readiness can be degraded while optional peer sync remains unavailable | `tests/test_service.py`, `tests/test_verification_surfaces.py` |
| Session and request authority | auth/API | `verified` automatic local-session bootstrap, bearer, CSRF | `adapter_specific` bearer plus non-secret lifecycle readiness | `verified` automatic create/resume with no code to paste | owner-only signing/bearer secrets; HTTP-only cookie; page-memory CSRF | invalid first-party metadata, expired session, or CSRF denial stays visible; retry remains explicit | `tests/test_auth.py`, `tests/test_web_security.py`, `docs/audits/2026-07-15-automatic-local-ui-session.md` |
| Cards, graph, Claims, and sources | service/domain | `verified` | `verified` | `verified` Meaning Atlas and inspectors | committed candidate assets | missing media or evidence remains partial; no teaching acceptance is inferred | `tests/test_api_contract.py`, `tests/test_library_graph_ui.py` |
| Broad spelling/IPA discovery leads | target_mining/service | read-only `GET /v1/discovery-targets` | read-only `discovery-targets`; offline batch miner/export | `/discovery`, paginated filters and page JSON export | optional external research SQLite; no Card/learner writes | missing dataset is unavailable; incomplete batch remains incomplete; leads are unreviewed | `tests/test_target_mining.py`, `tests/test_web_security.py`, `docs/BROAD_TARGET_DISCOVERY.md` |
| Universal Card plane | Card-plane contract and dedicated outbox | `verified` status/export/stage/operator-attested receipt import | `verified` same four operations | `verified_bounded` status, local stage, offline download; no receipt import | Hapa Language origin; strict receipt is operator-attested | no live Anvil/Overwind/network/process path; receipt producer/durability authenticity is unverified; staging stays `local_unacknowledged`; stale content stays `local_stale` | `tests/test_card_plane.py`, `docs/audits/2026-07-15-card-plane-release.md` |
| Profile, onboarding, and purpose consent | private service | `verified` | `verified` | `verified` | private learner ledger, export `never` | unavailable capability cannot receive a standing grant | `tests/test_onboarding_api.py`, `tests/test_onboarding_static.py` |
| Lessons, practice, progress, and reviews | learning service | `verified` | `verified` | `verified` | private learner ledger, export `never` | offline local use remains available; observations are not pedagogical proof | `tests/test_lesson_api.py`, `tests/test_lesson_cli.py`, `tests/test_lesson_player_ui.py` |
| Deterministic recommendations | recommendation projection | `verified` | `verified` | `verified` Today controls | non-storing projection over private state | unknown evidence remains neutral; no client-side fallback rank | `tests/test_recommendation_surfaces.py`, `tests/test_recommendation_ui.py` |
| Learning-intelligence authoring | learning-intelligence service | `verified` | `verified` | `verified_bounded` read projection only | private aggregates and revisions, export `never` | consent, derive, withdraw, revise, and select controls are not advertised in the browser | `tests/test_learning_intelligence.py` |
| Transfer trajectories | trajectory service | `verified` | `verified` | `intentionally_not_exposed` | private revisable hypotheses, export `never` | browser controls are unavailable; API/CLI never return raw practice | `tests/test_trajectory_surfaces.py` |
| Voice pronunciation | browser memory plus coded practice service | `verified_bounded` coded `/v1/practice` only | `verified_bounded` coded practice only | `verified` capture, playback, delete | raw audio stays in page memory and is never uploaded | MediaRecorder and permission remain unknown until runtime; text alternatives remain | `tests/test_voice.py`, `tests/test_voice_pronunciation_ui.py` |
| Contribution proposals and direct review | contribution service | `verified` | `verified` | `verified_bounded` propose and inspect | local candidate proposal; no teaching authority | direct review is not exposed in the proposal UI; governed decisions use the separate review workbench | `tests/test_contribution_studio_ui.py`, `tests/test_api_contract.py` |
| Governance and curated views | governance service | `verified` | `verified` | `verified` | local private review cases and projections, export `never` | declared authority is not verified authority; dissent remains inspectable | `tests/test_governance_service.py`, `tests/test_governance_ui.py` |
| Artifact lineage and publication | lineage service | `verified` | `verified` | `verified` conflict workbench | private action, signed outbox, then acknowledged origin receipt | local queue stays available when push is unavailable; intent remains `local_unacknowledged` | `tests/test_lineage_surfaces.py`, `tests/test_conflict_ui.py` |
| Hypercore peer transport | peer-sync runtime | `verified_bounded` | `verified_bounded` | `intentionally_not_exposed` | origin feeds and isolated replicas | sidecar sources and lock ship; missing Node dependencies report unavailable, mismatch reports degraded | `tests/test_sync_surfaces.py`, `tests/test_sync_runtime.py` |
| Offline peer-snapshot recovery | recovery center | `verified` | `verified` | `verified` | isolated snapshot store, never learner/public ledgers | partial, unverified, conflicted, quarantined, and discarded states remain distinct | `tests/test_recovery_integration.py`, `tests/test_recovery_center.py` |
| Event verification and JSON-LD interchange | interchange service | `verified` | `verified` | `intentionally_not_exposed` | public-safe projection; import is verify-only | invalid import never changes live state | `tests/test_interchange.py`, `tests/test_events.py` |
| Backup and live restore verification | backup service | `verified_bounded` | `verified_bounded` | `intentionally_not_exposed` | owner-selected plaintext copy containing private data | live restore is dry-run only; offline replacement owns rollback | `tests/test_backup.py`, `tests/test_api_contract.py` |
| Managed lifecycle | lifecycle service | `verified_bounded` status/automatic-session readiness/stop | `verified` launch/status/bootstrap-readiness/stop/repair | `intentionally_not_exposed` | authority-free runtime receipt and launcher result; browser session established independently | exact-instance challenge fails closed; repair applies only to a proven-dead receipt | `tests/test_lifecycle.py`, `tests/test_web_security.py` |
| Documentation reader | documentation registry | `verified` allowlisted assets | `intentionally_not_exposed`; agents read installed files | `verified` search/list/detail reader | immutable packaged docs with exact SHA-256 | changed, missing, or unlisted bytes fail closed | `tests/test_documentation_suite.py`, `tests/test_documentation_ui.py` |
| CLI orchestration wrappers | CLI | `intentionally_not_exposed` | `verified` about/doctor/init/launch/serve/smoke | `intentionally_not_exposed` | wrapper-specific; no new domain custody | wrapper failure is machine-readable and non-zero | `tests/test_cli.py`, `tests/test_smoke.py` |

## Parity gate

`tests/test_verification_surfaces.py` closes the API/CLI route map and validates
dry-run/idempotency controls for stored mutations. `tests/test_hapa_manifest.py`
binds this declared scope to the node manifest, constants, service capability
keys, documentation paths, and packaged assets. Feature-specific tests then
prove the transitions and the denial/degraded states named above.

## Access and verification for local readers

Use `python3 -m hapa_language` with the commands below. Compare the [HTTP routes](../hapa_language/api.py) with the [local CLI](../hapa_language/cli.py) on the same installation. The browser automatically establishes a same-origin session. Mutations also need CSRF protection. The public demo uses offline data.

These checks concern current access and visible results. The earlier release evidence above retains its original scope. A `partial` row means a surface is intentionally narrower or a current end-to-end check remains open.

| Capability | API | CLI | UI | Data source | Auth | Verification | Status |
| --- | --- | --- | --- | --- | --- | --- | --- |
| Reach the service | `GET /health` | `health` | Status indicator | Constant health result | Public HTTP | Compare the response with the CLI and check readiness separately. | partial |
| Inspect readiness | `GET /v1/readiness`, `GET /v1/capabilities` | `readiness`, `capabilities` | Status and capability gate | Service checks and available features | HTTP bearer or same-origin session | Compare required checks. A 503 from readiness can coexist with successful health. | partial |
| List operations | `GET /v1/routes` | `routes` | No full route list | Service route catalog | HTTP bearer or same-origin session | Compare method and path pairs with the [API guide](../docs/API.md). | partial |
| Inspect a Card | `GET /v1/cards` | `cards` | Meaning Atlas and inspectors | Bundled candidate assets | HTTP bearer or same-origin session | Match a Card ID and evidence state across surfaces. Inspect [content review](../docs/CONTENT_AUDIT.md) before treating a claim as teaching material. | partial |
| Read the editorial pilot | `GET /v1/review-edition` | `review-edition` | Local `/review-edition` page | Source-linked review material | Protected data request through bearer or browser session | Compare an item and its source reference without forging or publishing. | partial |
