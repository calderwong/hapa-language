# Hapa Language security and privacy release audit

Date: 2026-07-15  
Board card: `hlang-security-privacy-audit`  
Repository: `/Users/calderwong/Desktop/hapa-language`  
Evidence classes: `verified_fixture`, `verified_runtime`, `bounded_assumption`  
Status: focused release gates green; final full-suite evidence frozen below

## Outcome

The Prototype 0.1 security/privacy card passes its bounded local release gate.
Two stop-ship findings were reproduced and closed during this review:

1. selected state/secret paths could follow a symlink and create or modify data
   outside the chosen state root; and
2. the browser's legacy fragment-bootstrap behavior contradicted the invariant
   that authority never enters a URL.

The repaired runtime rejects symlinked selected roots and mutable storage
entries before creation/open, pins directory and file identity, and creates
secrets through directory-relative no-follow descriptors. The browser now uses
an explicit operator-paste claim form. Query/fragment bootstrap values are
scrubbed and rejected without exchange, and transient authority is cleared on
success, failure, and replay.

No known P0 remains in the reviewed single-local-operator boundary. Residual P1
hardening is explicitly listed below and does not expand the release claim to a
hostile same-user process, public host, multi-tenant service, or semantically
automatic privacy classifier.

## Standards and scope reviewed

This pass re-read and applied:

- the Hapa Protocol Standards and repository `AGENTS.md`;
- Product Requirements, Architecture, API and CLI contracts;
- the Threat and Assumption Register, Privacy, Backup/Recovery, Peer Sync,
  Offline Recovery, Governance, and Conflicts/Lineage documents; and
- the append-only Overwatch card acceptance criteria without editing or closing
  the board from this lane.

The implementation and evidence cover:

- literal loopback bind, exact Host/Origin, bearer/session/CSRF, bootstrap
  custody, request parsing, method/body/media limits, idempotency, CAS, security
  headers, error/log minimization, and static rendering;
- state-root, secret, database, sidecar, backup, peer-snapshot, and sidecar path
  containment;
- private/public/aggregate physical and logical separation, consent, public
  scanner/signature policy, publication acknowledgement, peer-cache isolation,
  and immutable lineage;
- deletion, retraction, withdrawal, media, backup/restore, migration, tamper,
  quarantine, replay, crash/failpoint, and dependency/runtime boundaries; and
- shared-core parity through service, API, CLI, and browser evidence.

The durable operating contract is [SECURITY.md](../SECURITY.md).

## Findings and disposition

### SP-01 — P0 closed: selected-root and secret-path symlink escape

**Pre-fix reproduction.** A temporary `STATE_ROOT/secrets` symlink to an outside
directory caused bearer creation to create `api-token` in that outside target
and changed permissions on the target directory. Supplying a symlink as the
explicit API state root similarly initialized databases/secrets outside the
selected path. This violated both mutable-state containment and the stop-ship
secret boundary.

**Repair.** The selected final component is normalized without early resolution
and rejected if it is a symlink or non-directory. Secret creation now opens and
pins the state and secret directories, uses directory-relative `O_NOFOLLOW` and
`O_EXCL`, checks owner/mode/type/link count, performs descriptor-based writes and
permission changes, and rechecks the visible directory/file identity before
return. API, service, configuration, and storage entry points preserve the
selected component long enough to reject it.

**Executable evidence.** The new gates prove no outside file, mode, sidecar, or
directory mutation for symlinked state roots, symlinked secret/database roots,
symlinked or hardlinked token/database/sidecar files, replaced roots, and a
deterministic concurrent visible-parent swap. Errors are path-free and stable.

### SP-02 — P0 closed: bootstrap authority in a URL

**Pre-fix reproduction.** The browser consumed `#bootstrap=...`. Although a URL
fragment is not sent in the ordinary HTTP request, it remains a browser URL and
can enter history, screenshots, extensions, copied locations, or telemetry.
That behavior contradicted the repository rule that credentials never enter
URLs.

**Repair.** The same-origin shell exposes an accessible password-style form for
a fresh operator-pasted value. A pure browser-session module detects bootstrap
keys case-insensitively in query/fragment locations, replaces the unsafe history
entry with a safe URL, never returns the URL value to the exchange function, and
clears the transient reference and input in `finally`. Unsafe locations block
protected loading until a fresh value is pasted. Server-side query credential
denial remains independent.

**Executable evidence.** Node runs the scrub/claim lifecycle with a canary. Safe
replacement URLs contain no canary; safe fragments remain unchanged; successful
exchange, failed exchange, and one-time replay all call the clearing boundary.
Live HTTP evidence proves digest-only in-memory bootstrap storage, exact-origin
exchange, HttpOnly/SameSite=Strict cookie, no response/log/persistent echo, and
stable replay failure.

### SP-03 — P1 closed: logical/physical state-root alias split

On macOS, a selected path below `/var` resolves physically below `/private/var`.
After root hardening, different layers briefly compared logical and physical
spellings, which could double-count or misclassify a managed backup. Storage now
canonicalizes the physical root only after the explicit final entry has been
no-follow pinned and identity matched. The platform-specific gate creates one
backup and observes exactly one total, managed, and receipt-backed bundle.

### SP-04 — P1 bounded: SQLite pathname-open race

The Python standard `sqlite3` API opens by pathname. Hapa Language validates and
pins the selected root, database root, database file, and sidecars before the
call and rechecks identity after it. A malicious process already controlling the
same OS account could still attempt a swap in that narrow interval. This release
does not claim hostile same-user isolation. The operator must use a private
account/state directory; public or adversarial local hosting is out of scope.

### SP-05 — P1 bounded: structural privacy is not semantic privacy

Recursive prohibited-key/canary scanning, opaque identity grammar, closed
schemas, consent facts, and signatures close registered machine channels. They
cannot infer that an otherwise allowed public label or opaque token contains a
person's name, location, or other sensitive meaning. Registry-issued identities
and explicit human review of every scope label remain publication controls.

## HTTP/security review matrix

| Boundary | Reviewed result | Evidence |
| --- | --- | --- |
| Bind/Host | Literal IPv4/IPv6 loopback only; exact bound Host | auth, web-security, release gates |
| Origin | Exact same origin required for browser unsafe requests; untrusted supplied origins denied | route-inventory release gate |
| Bearer/session/CSRF | Protected reads require bearer or session; every advertised `/v1` POST is authenticated; session mutations require CSRF | all advertised POST inventory, live exchange |
| Bootstrap | Operator-pasted only; one-time/short-lived/digest-only; URL values scrubbed and never exchanged | browser Node lifecycle and live server gate |
| URL/request target | Registered credential query names, absolute targets, fragment/backslash/malformed forms, and traversal probes fail closed/minimized | release adversarial target matrix |
| Body/media | 512 KiB maximum, no transfer encoding, JSON MIME only, duplicate nested keys and non-finite values rejected | web-security and release body matrix |
| Methods | Unsupported unsafe and discovery methods return `405` without mutation | release method matrix |
| Idempotency | All 26 currently advertised stored `/v1` mutations reject missing or unsafe keys without history/projection changes | machine route inventory gate |
| CAS/conflict | Aggregate version/projection digest conflicts do not silently overwrite | learning, lineage, snapshot, recovery gates |
| Responses/logs | Stable safe errors; no token, CSRF, bootstrap, canary, body, target, or state path echo; request logging suppressed | canary assertions and captured stderr |
| Browser policy | Restrictive CSP, no-store, frame denial, `nosniff`, same-origin policies, no CORS, text-only authored rendering | web-security/static/UI gates |

## Privacy and publication review matrix

| Custody boundary | Release conclusion | Limitation/owner |
| --- | --- | --- |
| Private learner/local | Separate SQLite file; private classes/export policy enforced; raw learner material cannot be relabeled public | Local operator owns device and retention |
| Public contribution/knowledge | Newly minimized public object, registered policy, recursive scan, and verified Ed25519 signature required | Publisher owns source/license/scope and semantic review |
| Consented aggregate | Separate active consent plus `allowed` and `cohort_safe`; withdrawal recalculates or invalidates later projections | Consent is purpose-specific and does not prove cohort ethics |
| Local public outbox | Immutable intent remains `local_unacknowledged` | SQLite presence and attempted network activity are not publication |
| Origin publication | Exact Hypercore feed/block/event/digest receipt required before `acknowledged` | Signatures prove custody, not truth or authority |
| Peer pull/snapshot | Verified bytes remain isolated peer observations; replica commands/CAS are append-only and deterministic | Never inserted/re-signed as local-origin public history |
| Retraction/withdrawal | Append tombstone/retraction, stop curated serving, withdraw media pointers/keys where possible | Prior peer copies and host backups may remain |
| Raw media | Explicit gesture/visible active state, browser memory only by default, text path remains usable | Browser/OS service may be remote |
| Backup | Explicit plaintext acknowledgement, exact four-member bundle, secrets/keys/media/cache excluded, verify before dry-run/restore | Operator supplies independent encryption and retention |

No test or document promotes candidate content to accepted-for-teaching,
interprets a signature as cultural authority, or describes technical custody as
linguistic truth.

## Storage, migration, backup, and crash review

- State, database, and secret directories are owner-only. Secret and database
  files are owner-only regular single-link files. Unsafe roots/entries fail
  before storage initialization or connection.
- Foreign application IDs, future schema versions, and inconsistent migration
  histories are inspected immutable/read-only and refused without byte, mode,
  sidecar, or metadata mutation.
- Event/outbox/receipt tables are append-only. Payload/event/feed chains and
  public signatures are verified; tampered or conflicting inputs are minimized
  and quarantined outside trusted projections.
- Backup creation uses online SQLite backup, private staging, fsync, atomic
  publish, deterministic operation identity, and exact manifest/member digests.
- Live API/CLI restore is verification-only `dry_run: true`; offline replacement
  requires a rollback bundle, staged migration, twice-identical rebuild
  digests, integrity checks, and guarded directory replacement.
- Failpoint/restart gates cover projection rollback, publication pointer gaps,
  backup publication, peer-snapshot object/database publication, stale CAS, and
  deterministic recovery projections.

## Frozen automated evidence

| Command | Result |
| --- | --- |
| `python3 -m unittest -v tests.test_security_release` | **24 tests passed** in **3.359 s** |
| Auth/web/storage/privacy/learning/backup boundary matrix | **44 tests passed** in **7.427 s** |
| Sync/runtime/peer-snapshot/recovery/lineage/first-Card matrix | **72 tests passed** in **25.647 s** |
| UI session-adjacent suites | **30 tests passed** |
| `node --check web/app.js` | exit 0 |
| `python3 -m unittest discover -s tests -v` | **494 tests passed** in **97.036 s** (independently frozen by integration owner) |
| `python3 -m hapa_language smoke` | pending final integrated-tree freeze |
| `python3 -m hapa_language doctor` | pending final integrated-tree freeze |
| `python3 -m pip check` | pending final dependency freeze |
| `(cd sidecar && npm ls --all --json)` | pending final dependency freeze |
| `(cd sidecar && npm audit --omit=dev --json)` | pending final dependency freeze |
| `git diff --check` | pending final evidence freeze |

The broad focused matrices were run independently of the full-suite command.
Tests use isolated temporary state roots and real loopback/sidecar processes
where the named contract requires them.

## Runtime and dependency evidence

| Component | Reviewed value |
| --- | --- |
| Operating system | macOS workstation; single-host evidence only |
| Python | 3.9.6; package contract is Python 3.9+ |
| Python runtime dependencies | standard library only; `pip check` clean |
| Python build dependency | `setuptools>=61`; lower-bounded, not hash-pinned |
| Node | v25.2.1 during this run; sidecar contract is Node 20+ |
| npm | 11.6.2 |
| Hypercore | lockfile/doctor exact `11.33.2` |
| Hyperswarm | lockfile/doctor exact `4.17.0` |
| npm lockfile | v3 |

The dependency audit reflects the registry state observed on 2026-07-15. It is
not a guarantee against undisclosed vulnerabilities. The app-local locked
sidecar and exact doctor checks are the reproducible runtime boundary.

## P0/P1 verdict

**P0: PASS.** The reproduced filesystem redirect and URL-authority findings are
closed with executable denial/nonmutation gates. No private canary reached a
public feed/export/status/log/static/persistent channel; no untrusted mutation
or false acknowledgement survived the reviewed matrix.

**P1: PASS WITH BOUNDED HARDENING.** No unbounded P1 prevents release inside the
single-local-operator prototype. The following work remains important:

1. Remove or further constrain the residual same-user SQLite pathname-open race
   when a practical descriptor-backed SQLite boundary is adopted.
2. Add CI/clean-install coverage across the claimed Python 3.9+ and Node 20+
   versions and supported operating systems, with pinned optional test tooling,
   line/branch thresholds, Draft 2020-12 instance validation, and generative
   state-machine/fuzz gates.
3. Add a future pre-migration backup receipt before any destructive schema
   version. Version 0-to-1 is additive and atomic, but does not discharge that
   future T-12 obligation.
4. Extend the live valid-command matrix across every advertised mutation for
   idempotent replay, changed-payload conflict, dry-run nonwrite, concurrent CAS,
   and exact error shape. The current release matrix exhaustively proves the
   universal pre-domain auth/origin/CSRF and idempotency syntax gates.
5. Replace the lower-bounded build environment with a reproducible hash-pinned
   build profile if distributable artifacts become a release boundary.
6. Continue explicit human privacy/license/scope review for otherwise allowed
   public label text; a structural scanner cannot close this semantic channel.

These items must be reconsidered if the application changes its trust boundary,
storage runtime, distribution model, or publication policy.

## Ownership and response

- The application owns exact machine enforcement, safe errors, immutable
  receipts, custody labels, and executable regression gates.
- The local operator owns OS-account integrity, foreground bootstrap handling,
  state-root permissions, backup encryption/location/retention, incident
  containment, and offline recovery decisions.
- A publisher/reviewer owns semantic privacy, source/license/consent authority,
  cultural scope, and the decision to append a public intent.
- A peer owns copies it already received; Hapa Language can append withdrawal
  facts and withdraw access where possible, not command remote erasure.

Any private canary in a public/static/log channel, credential in a URL, unsafe
state redirect, cross-origin or unauthenticated mutation, trusted projection of
tampered input, or `acknowledged` label without the exact immutable receipt is a
stop-ship incident. Keep the service offline, preserve state and verified
backups, and do not rewrite append-only history in place.

## Evidence hashes

SHA-256 values below freeze the final uncommitted release evidence reviewed by
this audit:

| File | SHA-256 |
| --- | --- |
| `docs/SECURITY.md` | pending final evidence freeze |
| `docs/audits/2026-07-15-security-privacy-release.md` | self-referential; excluded |
| `hapa_language/api.py` | pending final evidence freeze |
| `hapa_language/auth.py` | pending final evidence freeze |
| `hapa_language/constants.py` | pending final evidence freeze |
| `hapa_language/service.py` | pending final evidence freeze |
| `hapa_language/storage.py` | pending final evidence freeze |
| `tests/test_security_release.py` | pending final evidence freeze |
| `web/index.html` | pending final evidence freeze |
| `web/app.js` | pending final evidence freeze |
| `web/styles.css` | pending final evidence freeze |

Re-run the full gates and replace these hashes after any later integration
change to the named files.
