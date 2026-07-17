# Security and privacy operations

Status: implemented Prototype 0.1 release boundary  
Security review: 2026-07-17
Applies to: the local Python service, loopback API, browser UI, JSON CLI,
SQLite ledgers, backup/recovery, Node identity and Hypercore sidecar, and retained
peer snapshots

This document is the operating security contract for Hapa Language. It explains
what the current controls prove, who owns each boundary, and where the prototype
still relies on a trusted local operating-system account. It complements the
[threat register](THREAT_AND_ASSUMPTION_REGISTER.md),
[privacy policy](PRIVACY.md), and [architecture](ARCHITECTURE.md).

## Release boundary

Prototype 0.1 is a single-local-operator application. It binds to a literal
loopback address and is not a public, remote, or multi-tenant service. Local use
continues when the optional peer runtime is unavailable. No passing test in this
repository certifies a public-host deployment, a compromised operating-system
account, cultural authority, linguistic truth, teaching effectiveness, or
compliance with every jurisdiction.

The release follows four security rules:

1. Private learner custody is physically and logically separate from public
   publication custody.
2. Every mutation crosses one shared application core and has explicit
   authority, idempotency, and version/conflict behavior.
3. History is append-only; correction, withdrawal, and recovery add auditable
   facts rather than silently rewriting origin history.
4. A status describes only evidence already held. Availability, a network call,
   or a local outbox intent is never called peer acknowledgement.

## Assets, owners, and retention

| Asset | Location/custody | Runtime owner | Retention and deletion boundary |
| --- | --- | --- | --- |
| API bearer authority | `STATE_ROOT/secrets/api-token`, mode `0600` below owner-only directories | Local operator and Python authority manager | Persistent until the operator performs an offline state/secret rotation; never returned by HTTP |
| Browser session bootstrap | Empty-body, same-origin request carrying only exact first-party request metadata; no bearer or pasteable bootstrap secret | Authority manager and first-party loopback page | Creates a new session or resumes a valid cookie; no bootstrap value is generated, printed, stored, copied, or pasted |
| Browser session | Signed HttpOnly, SameSite=Strict cookie; CSRF value only in page memory | Authority manager and one same-origin page | Default session lifetime is 15 minutes; a reload automatically resumes a valid cookie and recovers its CSRF value, or creates a new session after expiry |
| Session signing key | `STATE_ROOT/secrets/session-key`, mode `0600` | Python authority manager | Persistent local secret; replacing it invalidates existing session cookies |
| Private learner history | `STATE_ROOT/database/private.sqlite3` | Shared application core | Local retention policy may append privacy/legal custody facts; protected payload is never moved to public custody by changing a flag |
| Local public history/outbox | `STATE_ROOT/database/public.sqlite3` | Shared core until a matching origin-feed receipt exists | Retractions/tombstones are appended; an intent alone remains `local_unacknowledged` |
| Universal Card outbox/receipts | `STATE_ROOT/card-plane/outbox.sqlite3` | Hapa Language owns origin events; receipt bytes are an operator-attested offline import | Local staging/export is never delivery; exact shape/bindings may advance truth, but producer identity and actual Postgres durability are not cryptographically verified |
| Hapa identity/private feed keys | Owner-only sidecar state below `STATE_ROOT/identity` and origin Hypercore storage | Node sidecar/local operator | Never emitted through HTTP, logs, Git, status, or backup bundles; key loss cannot be hidden |
| Peer snapshot/cache | Isolated snapshot store with immutable source/custody facts | Peer snapshot store and recovery center | An observation never becomes a locally originated public event; delete/forget actions are local annotations and do not erase a peer's copy |
| Browser microphone bytes | Current page memory/Blob URL only | Browser page and operator | No default upload or persistence; stop/delete/navigation revokes the local object URL and clears retained page state |
| Database backup v2 | Owner-selected directory with three databases and two manifest files | Local operator | Plaintext private data; operator chooses independent storage, encryption, access, and retention |
| Static source/content | Git checkout | Repository maintainers | Must contain no mutable state, authority, learner content, private key, or recording |

`HAPA_LANGUAGE_STATE_ROOT` selects mutable local state. The default is outside
the repository. The runtime creates the selected root, database root, and secret
root with owner-only permissions. It does not claim secure deletion from flash
storage, filesystem snapshots, host backups, browser/OS telemetry, or earlier
peers.

## Trust boundaries and data flow

```text
operator/CLI bearer -----> exact loopback Host -----> shared application core
first-party page --------> automatic session bootstrap
same-origin page --------> session + Origin + CSRF -> shared application core
                                                    |-> private SQLite ledger
                                                    |-> public SQLite outbox
                                                    |-> Card-plane SQLite spool
                                                    |-> plaintext backup (explicit)
                                                    `-> Node sidecar -> origin Hypercore receipt

verified peer bytes -> isolated peer snapshot/recovery projection
                    -X-> local-origin public history
```

The UI, API, and CLI are adapters. None owns a second domain transition. Static
shell files can be fetched without learner authority, but they contain no
private state. `/health` is the sole unauthenticated capability response;
`/session/bootstrap` is only the constrained automatic local-session bootstrap.
Protected capabilities and all `/v1/*` data require a bearer token or valid
browser session.

## Loopback authority and browser session

- The listener accepts only a literal IPv4 or IPv6 loopback address. Hostnames
  such as `localhost` are deliberately outside the binding contract.
- Every request requires the exact bound `Host`. A supplied `Origin` must be the
  exact HTTP origin. Browser unsafe requests require that exact `Origin`.
- API clients use `Authorization: Bearer`. Browser clients use an HttpOnly,
  SameSite=Strict session cookie and `X-Hapa-CSRF` on every unsafe method.
- The first-party page automatically sends an empty-body
  `POST /session/bootstrap` with exact Host and Origin,
  `Sec-Fetch-Site: same-origin`, and
  `X-Hapa-Bootstrap: first-party-ui-v1`. A valid cookie is resumed; otherwise a
  new 15-minute signed session is created. The response contains only session
  state, expiry, and the CSRF value needed in that page's memory.
- The launcher and lifecycle commands emit only the clean local URL and
  non-secret `automatic_same_origin` readiness metadata. They do not create or
  print a browser bearer, bootstrap code, cookie, CSRF value, or signing key.
- If the root request query contains a registered credential name, the server
  discards the entire query and redirects to `/` without consuming or reflecting
  its value. Other credential-shaped request queries are rejected before
  routing. If a fragment contains a case-insensitive `bootstrap` key, the page
  removes it from history and then uses the normal automatic session path.
- The page does not use Local Storage, Session Storage, IndexedDB,
  JavaScript-readable cookies, or the clipboard for authority. CSRF authority
  remains only in page memory. Only a pre-dispatch response with HTTP `401` and
  top-level `stage: auth` triggers one automatic startup/load reconnect and
  retry; a visible retry remains available for unavailable or repeated failure.
  Request/domain failures lack that marker, and unsafe domain mutations are not
  silently replayed.
- Automatic bootstrap does not authenticate one local process against another.
  Its first-party metadata is a browser request boundary, while the release
  continues to trust the local operating-system account. A hostile process with
  the same account remains outside the security claim.

Prototype 0.1 has no online bearer, session-signing-key, or identity-key
rotation workflow; stop the service and preserve custody evidence before
performing any manual secret recovery.

## HTTP request and response controls

| Control | Enforced behavior |
| --- | --- |
| Body limit | JSON bodies are limited to 512 KiB before parsing |
| Encoding | `Transfer-Encoding` is rejected; a single valid `Content-Length` is required when a body is expected |
| Media type | JSON commands require `Content-Type: application/json` |
| JSON grammar | Invalid UTF-8/JSON, duplicate keys at any object depth, and non-finite numbers are rejected |
| Methods | Unsupported `PUT`, `PATCH`, `DELETE`, `OPTIONS`, and `TRACE` requests receive a minimized `405` and cannot mutate state |
| Request target | Absolute targets, fragments, malformed percent escapes, backslashes, URL credentials, and unregistered paths are rejected or remain inert logical identifiers |
| Mutation replay | Every advertised stored `/v1` mutation requires a 1–128 character safe `Idempotency-Key`; command/key reuse is deterministic and different-command reuse conflicts |
| Concurrency | Aggregate versions and projection digests are compare-and-set boundaries; stale state conflicts instead of silently overwriting |
| Browser forgery | Exact Host/Origin plus session and CSRF are required before body/domain mutation |
| Automatic auth recovery | Only a typed pre-dispatch `401` with top-level `stage: auth` permits one startup/load reconnect; domain failures and unsafe mutations are not replayed |
| Cross-origin reads | No CORS allowance is emitted |
| Responses | JSON errors contain a stable code, safe description, and status; they do not echo bodies, targets, tokens, CSRF values, filesystem paths, or rejected private content |
| Browser policy | Responses use no-store, `nosniff`, frame denial, same-origin opener/resource policies, no-referrer, permissions policy, and restrictive static/API CSPs |
| Rendering | Authored/API strings are inserted as text; no inline script or `innerHTML` content channel is used |
| Logging | The HTTP adapter suppresses default request-target logging; health/status/static responses do not contain authority or learner content |

Authentication, origin, CSRF, and idempotency denials are checked against the
machine-readable route inventory. A rejected request must leave both private and
public event histories and projection digests unchanged.

## Filesystem and secret containment

Before creating or opening mutable state, the runtime rejects a selected final
state root that is a symlink or non-directory. It opens and pins the selected
directory and its database directory, compares device/inode identity on later
operations, and canonicalizes the physical path only after that selected entry
has passed the no-follow check. This preserves an explicit symlink rejection
while treating normal platform path aliases such as macOS `/var` and
`/private/var` as one physical state root.

Secret creation uses directory-relative descriptors, `O_NOFOLLOW`, `O_EXCL`,
owner checks, single-link regular-file checks, and descriptor-based permission
changes. Existing secret directories/files that are symlinks, hardlinks,
foreign-owned, non-regular, or group/world-accessible fail closed. A concurrent
replacement of the visible `secrets` path cannot redirect the descriptor-pinned
write.

SQLite database files and `-journal`, `-shm`, and `-wal` sidecars must be
same-owner, single-link regular files. Symlink/hardlink targets and replaced
state/database roots fail before a connection. Foreign or future-version
databases are preflighted read-only and remain byte-, mode-, and sidecar-
unchanged when rejected.

Python's standard `sqlite3` interface still opens a database by pathname after
the descriptor preflight. The runtime rechecks identity after opening, but a
malicious process already controlling the same OS account could race that
pathname interval. This is a documented Prototype 0.1 residual, not a claim of
same-user hostile-process isolation. Run the service under a private local
account/state directory and treat compromise of that account as compromise of
the application.

## Private, public, aggregate, and peer boundaries

| Boundary | Required evidence | Forbidden promotion |
| --- | --- | --- |
| Private learner/local | Private privacy class, `never` or `private_backup` export class, private SQLite file | A visibility toggle cannot turn a private attempt into a public object |
| Public knowledge/contribution | New minimized public object, public privacy/export class, source/license/policy validation, verified signature | Candidate content cannot self-promote to accepted teaching canon |
| Aggregate research | Separately derived payload, explicit `consent.allowed`, `consent.cohort_safe`, minimized public partition | Consent to learn cannot be inferred as consent to research |
| Local publication intent | Immutable signed event plus pending outbox | SQLite presence or an attempted network call cannot mean published |
| Acknowledged origin publication | Exact immutable Hypercore feed/block/event/digest receipt | Replica transfer or adapter availability cannot substitute for origin acknowledgement |
| Peer observation/snapshot | Verified transport/custody and content closure in an isolated peer store | Peer bytes cannot be re-signed or inserted as a local-origin public event |

The recursive public scanner denies registered raw attempts, learner identity,
transcripts, audio/video, recordings, hesitation/mastery evidence, private
notes, biometrics, sensitive attributes, and release canaries. Public signatures
prove byte custody and ancestry; they do not prove cultural authority, consent
authority, claim truth, or pedagogical quality.

The scanner is structural, not semantic. Otherwise allowed public labels and
opaque tokens can still encode a name, address, or sensitive fact. Registry
authority and explicit human review of every public scope label remain release
requirements. Rejected inputs are represented by bounded reason/fingerprint
facts rather than retained unsafe bodies.

## Consent, media, deletion, and withdrawal

- Microphone/camera activation requires an explicit gesture and visible state.
  The complete lesson remains usable with text and keyboard only. Browser/OS
  speech may use an external service; the UI must not claim local processing
  without runtime proof.
- Contribution preview must name the exact minimized payload, audience,
  license, identity mode, and withdrawal limits before an intent is created.
- Consented research is separately generated and can be withdrawn by an
  append-only action that recalculates or invalidates affected derivatives.
- Unpublished protected material may be removed under the owner's retention
  policy. A minimum non-sensitive custody fact may remain when legally or
  operationally required.
- A published correction, retraction, or withdrawal appends a tombstone,
  removes the object from curated serving views, and withdraws media pointers
  or keys where lawful and technically possible. It never rewrites signed
  ancestry.
- Previously replicated bytes may remain with peers. The application does not
  promise cryptographic erasure or remote deletion it cannot prove.

## Backup, restore, migration, and crash behavior

A backup is an explicitly acknowledged plaintext private-data operation. The
backup v2 bundle has exactly `private.sqlite3`, `public.sqlite3`,
`card-plane.sqlite3`, `manifest.json`, and `manifest.sha256`.
API/session signing secrets, identity
private keys, Hypercore signing material, peer caches, and artifact/media bytes
are excluded. Creation uses SQLite online backup, private staging, fsync, and
rename publication; retries use the deterministic operation identity.

Verification checks manifest/member digests, SQLite integrity and application
identity, supported migration history, event payload/digest/feed chains,
Card-plane immutable event/receipt bindings, append-only triggers and source
heads, partition/export policy, cross-partition identifiers, and public
signatures when public history exists. The runtime detects and rejects legacy
four-member backup v1 bundles; it does not claim an in-place v1 migration.
Live API/CLI restore is dry-run only and must report
that live databases remain unchanged. Offline replacement first creates a
rollback bundle, migrates and replays in staging, requires deterministic rebuild
digests, and then uses guarded directory replacement.

Future destructive migrations require a separately preserved pre-migration
backup before version advancement. Device loss still requires an independently
stored backup. Artifact bytes have an independent retention/recovery plan and
must remain truthfully `missing` or `partial` after database-only recovery.
The artifact vault streams source bytes through bounded SHA-256 verification,
publishes regular files with fsync plus atomic rename, and anchors all managed
artifact/class/prefix access to no-follow directory descriptors. Configured
byte, metadata-size, and file-count ceilings fail closed.

The Wiktionary custody vault is a separate exact-lock boundary. Its source
cohort contains 18 artifacts: six raw dumpstatus JSON documents, six raw SHA-1
manifests, and six XML bzip2 objects. Raw publisher metadata is acquired by one
bounded non-resumable identity GET and must match its locked length/SHA-256.
XML resume is bound to ETag plus Last-Modified, sends If-Range, requires exact
range/length/final-URL behavior, and replays local hashes before continuation.
Offline closure reparses both publisher documents, requires one non-conflicting
job/checksum relation, stream-validates bzip2/XML with no trailing bytes, and
publishes neither inventory nor cohort before 18/18 artifacts plus six relation
receipts deep-verify. Inventory publication itself is built only from that
deep basis. The final seal holds a cohort-wide exclusive lock, repeats the
canonical deep check immediately before cohort publication, and after writing
the cohort receipt repeats every current-byte hash and metadata/XML semantic
check through the canonical reader. Any failure in that post-publication pass
removes the newly written cohort receipt before returning failure. Owner-only mode, single-link
files, checked directory identities, exact managed-namespace enumeration, and
unknown/symlink rejection fail closed on local replacement or closure drift.
Synthetic fixtures use a distinct lock/receipt schema and root; production
binds the exact canonical lock digest and `synthetic: false`. Ordinary status
reports receipt presence and current lengths, not current content integrity.
URLs, paths, validators, and raw metadata are redacted from
operator projections. Ordinary status remains receipt-and-length-only; a
successful final acquisition step and every explicit verify job instead return
closed, digest-bound deep evidence for all 18 members, six relations, and the
cohort/inventory/relation receipts. That evidence is accepted only as one
canonical production identity bundle: exact lock ID/schema/digest,
`synthetic: false`, production receipt schemas, 18/6 and byte totals, and the
matching production vault. Fixture identity and self-rehashed tampering fail;
defensive projection atomically drops every deep claim on mismatch. The separate six-member siteinfo2 namespace dependency
is not admitted by this source lock.
Persisted artifact v1
metadata retains its existing availability enum; `partial` is a derived
verification state for an interrupted content/metadata publication and is
never written as artifact v1 metadata. Restart removes incomplete staging
files, while a same-byte, same-policy retry can finish an interrupted
publication without changing an already complete record.

Backup v2 still deliberately excludes the entire artifact vault and dedicated
`STATE_ROOT/corpus/corpus.sqlite3` database. The vault's
source, license, consent, retention, derivation, and optional
`extensions.dataset_snapshot` relationships describe local custody, but do not
claim that database-only backup v2 protects those bytes. Full artifact backup
and restore remains a separately versioned backup-v3 release gate. V3 now
closes registered current-refresh provider and acquisition bytes and repeats
deep vi↔ko restore queries; only a real 24-record run can satisfy that gate for
the production current snapshot.

The corpus database has a distinct application ID and hashes the exact ordered
migration script. Startup refuses foreign, future, partial, or digest-drifting
databases before adoption. Its directory, database, and SQLite sidecars must be
owner-held, single-link, non-symlink regular objects; state, corpus-root, and
database inode identities are pinned across operations. Foreign keys, WAL,
FULL synchronous writes, immediate write
transactions, exact source-byte title identities, deterministic projection
digests, bounded query limits, and required-index plan audits are enforced.
Corpus rows contain bulk source/projection facts and only minimized private
decision references; raw learner history and publication events remain in their
existing ledgers.

Card-plane receipt import has no trusted live Overwind channel, Postgres
connection, signature, or MAC. It validates an operator-supplied object's exact
shape and binding to staged history only. A process controlling the same local
account can therefore forge an otherwise valid `durable: true` receipt and
advance the bounded `acknowledged` projection. Prototype 0.1 treats that state
as operator-attested import truth, not independently authenticated subscriber
custody.

Append-only ledgers, outboxes, publication receipts, lineage records, and peer
snapshot commands use deterministic IDs, idempotency, and/or compare-and-set
versions. Explicit failpoint tests cover interrupted database/outbox pointer
updates, online backup publication, snapshot object/database publication, and
offline restore displacement. Recovery adopts a complete verified result or
reports a truthful partial/quarantined state; it does not fabricate success.

## Tamper, conflict, and quarantine

Trusted projections require valid schema, canonical payload/event digests,
feed sequence and previous digest, partition policy, and required signatures.
Tampered content, unknown/blocked keys, wrong parent, duplicate event ID with a
different digest, conflicting feed position, invalid source closure, and forged
or erased quarantine basis remain outside trusted projections.

Conflict handling is set-based and permutation-invariant. Competing cultural
claims coexist; technical reconstruction does not choose a winner. Quarantine
records use bounded machine facts and content fingerprints, and identical
invalid replay is idempotent rather than an attacker-controlled count signal.

## Threat-control release map

The canonical definitions and residual boundaries remain in the
[threat register](THREAT_AND_ASSUMPTION_REGISTER.md). This table identifies the
current executable release evidence.

| Threat | Primary executable evidence |
| --- | --- |
| T-01 authority theft | `test_auth`, `test_web_security`, `test_verification_security`, `test_security_release` |
| T-02 edited/forged history | `test_events`, `test_storage`, `test_verification_storage`, `test_backup`, `test_hypercore` |
| T-03 private-to-public leak | `test_privacy`, `test_learning_intelligence`, `test_sync`, `test_conflict_hypercore`, `test_security_release` |
| T-04 false reversible deletion | `test_learning_intelligence`, `test_lineage_workbench`, `test_peer_snapshots`, `test_recovery_center` |
| T-05 majority erasure | `test_conflicts`, `test_governance`, `test_lineage_workbench` |
| T-06 silent canon promotion | `test_domain`, `test_governance`, `test_contribution_studio_ui`, `test_first_card_e2e` |
| T-07 deceptive missing media | `test_artifacts`, `test_sync`, `test_lesson_player_ui`, `test_first_card_e2e` |
| T-08 overstated peer state | `test_hypercore`, `test_sync_runtime`, `test_sync_surfaces`, `test_peer_snapshots`, `test_recovery_center` |
| T-09 import/identity conflicts | `test_interchange`, `test_conflict_interchange`, `test_conflict_sync`, `test_conflict_hypercore` |
| T-10 rights/sensitive contribution | `test_contracts`, `test_privacy`, `test_contribution_studio_ui` |
| T-11 invisible capture | `test_voice`, `test_voice_pronunciation_ui`, `test_multimodal_timeline` |
| T-12 destructive backup/upgrade | `test_backup`, `test_storage`, `test_verification_storage`, `test_recovery_center`, `test_security_release` |
| T-13 injection/XSS | `test_web_security`, `test_ui_static`, `test_security_release` |
| T-14 decorative/gameable scoring | `test_practice_evidence`, `test_learning_intelligence`, `test_golden_fixtures` |
| T-15 order/lineage/quarantine settlement | `test_conflicts`, `test_conflict_hypercore`, `test_lineage_workbench`, `test_peer_snapshots` |

## Dependency and platform boundary

The Python application core has no third-party runtime dependency; it requires
Python 3.9 or newer and SQLite from that runtime. The build requirement is
`setuptools>=61`, not a fully hash-pinned build environment. The optional Node
sidecar requires Node 20 or newer and lockfile-pins `hypercore@11.33.2` and
`hyperswarm@4.17.0`. `npm ci`, `npm audit --omit=dev`, sidecar doctor, Python
doctor, and the isolated two-process tests are release gates.

The 2026-07-15 release was exercised on one macOS workstation. Python/Node/OS
matrix coverage, a clean wheel-only sidecar installation, coverage thresholds,
and generative/fuzz testing remain open hardening work. A wheel-only Python
install may truthfully report the sibling sidecar unavailable.

## Operator checklist

Before release or after a suspected incident:

1. Stop the foreground service and preserve the state root and any relevant
   verified backup; do not edit an append-only database in place.
2. Confirm the selected state root and backup destination are private,
   owner-controlled real directories rather than links.
3. Run `python3 -m hapa_language doctor`, the focused security suite, the full
   unit suite, `python3 -m hapa_language smoke`, and the locked sidecar audit.
4. Treat any private canary in a public feed/export/status/log/static asset,
   any unauthorized mutation, any unverified publication claim, or any
   redirected state/secret/database write as stop ship.
5. If a key or token may be exposed, keep the service offline. Prototype 0.1
   does not automate trustworthy online rotation; preserve custody and follow a
   reviewed recovery procedure before issuing new authority.

The current browser-session control and its bounded residual risks are recorded
in [the 2026-07-15 automatic local-session supersession audit](audits/2026-07-15-automatic-local-ui-session.md).
The earlier
[2026-07-15 security/privacy release audit](audits/2026-07-15-security-privacy-release.md)
is preserved as dated historical evidence of the former manual-claim repair.
