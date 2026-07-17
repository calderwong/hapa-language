# Threat and assumption register

Status: active release gate  
Reviewed: 2026-07-15

This register separates verified controls from assumptions. A passing fixture proves the stated implementation boundary, not safety in an untested public deployment.

## Threats

| ID | Threat | Required control | Release evidence | Residual boundary |
| --- | --- | --- | --- | --- |
| T-01 | A browser or local process steals authority | Literal-loopback binding, exact Host/Origin, constrained empty-body first-party session bootstrap, HttpOnly SameSite=Strict session, page-memory CSRF pair, scoped bearer token, and no credentials in URLs/logs/launcher output | Auth, web-security, lifecycle, and runtime probes; 2026-07-15 automatic-session supersession audit | First-party request metadata does not distinguish a hostile process under the same OS account; a compromised user account can act as that user |
| T-02 | Event history is edited, reordered, or forged | Append-only triggers, digest chain, Ed25519 signature, feed sequence, verify/quarantine | Mutation rejection, tamper fixtures, reopen/replay | Signatures prove custody, not truth |
| T-03 | Private learner struggle leaks into public feeds | Separate private feed/tables, deny-by-default export policy, minimized consented derivative, prohibited-key/canary scanner, opaque identity grammar, explicit scope-label publication review | Canaries plus prose-ID and Unicode-boundary tests across export/API/static/log/backup/feed paths | No syntactic scanner can infer semantic privacy in an allowed public label or opaque token; registry authority and human publication review remain required |
| T-04 | Consent is mistaken for reversible peer deletion | Pre-publish irreversibility warning, explicit audience/license/identity, tombstone/retraction, media pointer withdrawal | Consent and withdrawal lifecycle test | Previously replicated bytes may remain |
| T-05 | Majority vote erases a minority or regional account | Scoped claims, multiple facets/views, preserved dissent, separation of duties | Competing-claim and review-authority tests | Governance can still be abused socially; auditability is not justice |
| T-06 | Machine or learner text silently becomes teaching canon | Proposal-only transitions and reviewer-scoped acceptance | Unauthorized promotion failures | Reviewers can be wrong; scope/evidence stay visible |
| T-07 | Missing media makes a Card deceptive or unusable | Availability metadata, useful text fallback, content digest/license, partial truth state | Sparse/missing-media two-peer test | Some embodied distinctions cannot be fully taught without media |
| T-08 | Hypercore or peer state is overstated | Acknowledgement receipts, pending/local-unacknowledged/degraded/partial/quarantined states | Two-process replication and failure matrix | Internet-scale discovery/abuse resistance is not claimed |
| T-09 | Imported identity/event conflicts corrupt projections | Feed declaration, trusted/unknown/blocked states, id+digest idempotency, name/key conflict quarantine | Invalid key/schema/chain/duplicate tests | Human trust decisions remain contextual |
| T-10 | A contribution contains unlicensed or sensitive material | Source/license/consent schema, artifact policy, review gate, redacted withdrawal receipt | Invalid license/consent fixtures | The prototype cannot independently detect every rights violation |
| T-11 | Voice/camera capture starts or persists invisibly | Explicit gesture, active indicator, capability truth, no retention by default, stop/recovery | Permission-denied, unavailable, active/stop tests | Browser/OS speech may use an external service |
| T-12 | Backup or upgrade destroys custody | Owner-only runtime, pre-migration backup, versioned migrations, atomic writes, restore verification | Clean-state migration and backup/restore replay | Device loss requires an independently stored backup |
| T-13 | XSS or content injection exfiltrates local data | Text-only rendering for authored content, restrictive CSP, no inline script, schema validation | Injection and response-header tests | Browser vulnerabilities are outside app control |
| T-14 | Scoring becomes decorative or gameable | Evidence-linked reversible ledgers, idempotency, separate credit classes, zero-credit invalid events | Duplicate/out-of-scope/reversal fixtures | Metrics can influence behavior and require ongoing review |
| T-15 | Arrival order, presentation merging, forged/erased quarantine, identity prose, or a forged terminal action silently settles cultural knowledge | Exact canonically ordered ArtifactRefs, exact-head CAS, set projection, source-basis quarantine validation, pinned projection identity, exact-byte/canonical-object fingerprints, opaque identity/public-label split, exact empty extensions, null-only optional lineage envelope metadata, presentation-only MVR allowlist, scoped supersession, origin-owned terminal receipts whose proof survives ancestor compensation | Unicode/surrogate and prose-ID parity, permutation, replay/byte-variant, collision, fork/synthesis, presentation MVR, cycle/version, source-basis forge/erase, envelope metadata parity, privacy, and two-peer lineage tests | Without the source basis an empty accepted-only view proves internal consistency, not that observations were not omitted; allowed public labels still require semantic privacy review, and technical lineage does not verify cultural authority or truth |
| T-16 | A fixture-accepted lexical extractor or a mixed-rights dependency is presented as production-ready | Closed artifact inventory, exact runtime and wheels, exact public-domain vocabulary, real revision fixture provenance, recursive fixture RSS/output/deadline supervisor, separate fixture/production eligibility, typed dependency/resource blockers | Offline clean install, repeat builds, six supervised edition receipts, tiny no-fork full-dump receipt, vocabulary differential, external-network-call and Commons-redirect audits, recursive-child/output/deadline/exit-race adversarial tests, schema/postfilter negatives, inventory tamper tests | Adapted fixtures do not prove the complete same-XML dependency fixed point, dated siteinfo semantics, or a complete Commons redirect map; macOS provides no enforced `RLIMIT_AS`, and the fixture RSS envelope is not production-scale evidence |

## Assumptions to verify or keep bounded

| ID | Assumption | Current status | Required response |
| --- | --- | --- | --- |
| A-01 | Python 3.9+ and Node 20+ are available | Verified on this macOS workstation only | Doctor reports exact versions; package does not claim other hosts until tested |
| A-02 | Port 8893 is free and unassigned | Verified locally on 2026-07-14 | Startup refuses collision; environment override is explicit |
| A-03 | Hypercore 11.33.2 sparse APIs behave as pinned | Supported by local Hapa implementations and package docs | App-local install plus isolated two-process test |
| A-04 | Ten candidates cover the engineering stress slice | Product inference, not community validation | Keep all candidate/not-accepted; audit per-Card sources and gaps |
| A-05 | A lesson revision derived from aggregate evidence helps | Unproven until comparative delayed-transfer evidence | Label adapted, preserve baseline, record cohort/sample/uncertainty |
| A-06 | Browser voice/media APIs are usable and local | Varies and local processing is unverified | Capability-detect; never require; never claim local without proof |
| A-07 | A reviewer has the relevant cultural/teaching authority | Not inferable from account ownership | Store declared scope, role, conflicts, and decision provenance |
| A-08 | JSON-LD consumers preserve Hapa extensions | Not assumed | Round-trip unknown fields and retain native canonical JSON |
| A-09 | Local-first use implies one trusted human account | Prototype boundary only | Loopback and scoped sessions; no multi-tenant/public-host claim |
| A-10 | Six page fixtures predict full-dump extractor cost and coverage | Explicitly unproven | Keep production execution false until the dated dump and dependency closure are backed up and a bounded scale receipt is retained |

## Stop-ship conditions

- any private canary appears in a public feed, export, health response, log, static asset, or unscoped backup;
- a Card or claim can self-promote from candidate to accepted-for-teaching;
- tampered, unknown-key, wrong-parent, or duplicate-ID/different-digest events enter a trusted projection;
- UI, API, and CLI produce different state transitions or receipts for the same command;
- the app reports synced/published without a verifiable acknowledgement;
- the first Card cannot complete without camera, microphone, network, or English pivot;
- a mutation works cross-origin, without CSRF/session/bearer authority, or with a credential in the URL;
- the package writes mutable state into Git or overwrites origin history during replay/restore; or
- production extraction or unrestricted release starts while any Wiktextract rights, real-dump dependency, backup, or scale/memory blocker is open.
