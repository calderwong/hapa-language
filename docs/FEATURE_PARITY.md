# Feature parity

Status: verified with declared surface exceptions for Prototype 0.1  
Reviewed: 2026-07-16
Owner: `hapa-language-node`

Hapa Language has one application core. The loopback API and JSON CLI expose
the same 104 advertised HTTP operations through an exhaustive route-to-command
map. The CLI has 119 leaf commands because it also owns lifecycle, diagnostic,
and direct durable-worker wrappers. Browser parity is scoped to the learner,
curator, data-foundation,
opportunity, lineage, recovery, and documentation workbenches actually shipped;
this matrix does not turn an absent browser control into a hidden promise.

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
| Data Foundation and Opportunity Lab | data-foundation service plus durable current-refresh and exact core-six Wiktionary acquisition ledgers and hybrid receipt projection | `verified` protected status, pure custody and hybrid projections, durable plan/fetch/build/verify current-refresh jobs, durable plan/acquire/verify Wiktionary jobs, CAS controls, catalog, lexicon, discovery, ranking, private triage, candidate marking/drafting, and full-backup routes | `verified` equivalent JSON commands, including pure `data current status` and `data hybrid status`, all dry-run/CAS job controls, and direct one-pass workers | `verified_bounded` fail-closed current-refresh progress/lineage/gates, Wiktionary 18-member/six-relation custody readiness, hybrid authority/readiness boundary, and accessible durable consoles; no hybrid activation control | hybrid status is append-only receipt inspection: SQLite remains canonical, Elasticsearch/Redis remain disposable, and Overwind remains reviewed-Card-only; job events are local-private append-only/export-never; Wiktionary dumps remain non-queryable/unextracted/unbacked-up; forged output remains a candidate proposal | production Elasticsearch document streaming, real-corpus build/benchmark, alias execution/read routing, Redis socket/cache routing, and reviewed Overwind delivery remain absent; neither the real current 24-record fetch/build nor the corrected 2,161,846,753-byte Wiktionary custody cohort/extraction has run; activation, rollback, and lineage repair remain intentionally absent; all 30 production directions remain `resource_gap` until independent evidence and exact pair/domain calibration exist | `tests/test_elasticsearch_runtime.py`, `tests/test_current_refresh_jobs.py`, `tests/test_current_refresh_surfaces.py`, `tests/test_wiktionary_acquisition.py`, `tests/test_wiktionary_acquisition_jobs.py`, `tests/test_data_foundation_surfaces.py`, `tests/test_data_foundation_ui.py`, `tests/test_opportunity_discovery.py`, `tests/test_opportunity_value.py`, `tests/test_full_data_backup.py` |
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
