# Backup and recovery

Status: implemented backup v2 and full-data backup v3 custody contracts

Full-data backup v3 reserves its complete logical byte-copy worst case through
the shared [device-scoped capacity coordinator](CAPACITY_RESERVATIONS.md), even
when an APFS clone is initially eligible. This prevents a clone fallback or a
concurrent builder from spending the same capacity promise. V3 restore also
reserves the target device for the entire staged logical closure while any
replaced target remains allocated. Byte copies, large hashes, and SQLite
online snapshots invoke the lease guard at bounded progress intervals. Backup
admission may use a valid macOS important-usage measurement for the copy peak,
but immediately free space must independently preserve the untouched reserve
plus its safety guard. The manifest binds the actual shared reservation digest,
measurement/expiry, peak, aggregate-before/after values, reserve, and guard.
For portable offline verification, “binds” means embedded byte and arithmetic
self-consistency only. The required authority-scope claim explicitly excludes
live-ledger and operation authority; proving actual admission still requires the
trusted local capacity ledger.

A reserve breach removes staging and leaves the old target uninstalled and
untouched. During replacement restore, the displaced target remains intact
through every installed-tree corpus, application, opportunity, job, current,
and legacy-provider audit. Only a fully audited new target commits. Any final
audit failure atomically restores the displaced target and removes the failed
installation. Once installed audits and reservation release commit, failure to
delete the hidden old target returns `ok=true`, `committed=true`, and a typed
`committed_with_cleanup_debt` state. A durable debt marker binds the backup and
target hashes plus the displaced and installed directory device/inode
identities. A retry verifies every binding before removal; an unmarked path or
identity replacement remains untouched and fails closed as visible debt. The
retry never stages or displaces another copy. Capacity control storage is rejected if it overlaps state,
backup output, or a restore target. Legacy v2 bundles remain verifiable, but v2 restore is blocked as
`legacy_restore_capacity_uncoordinated` until migrated to a verified v3 bundle.
Applies to: the private/public event ledgers and dedicated Card-plane spool under
`HAPA_LANGUAGE_STATE_ROOT`

## What a backup contains

A backup v2 bundle is an owner-selected directory with exactly five files:

- `private.sqlite3`, containing private learner/local history;
- `public.sqlite3`, containing local public history and publication receipts;
- `card-plane.sqlite3`, containing immutable Universal Card events, imported
  durable receipts, quarantine, and idempotency history;
- `manifest.json`, naming all three databases, their byte lengths and SHA-256 digests;
- `manifest.sha256`, covering the canonical manifest bytes.

The bundle is a **plaintext owner-selected copy**. It contains private data and
must be stored with the same care as the live private database. This prototype
does not claim that the bundle is encrypted. Use an independently verified
encrypted volume or archive if protection at rest is required.

Only the three databases are copied. Bearer tokens, session cookies and signing
keys, CSRF values, identity private keys, and artifact bytes are excluded by
default. The dedicated `STATE_ROOT/corpus/corpus.sqlite3` database is also
excluded. Backup v2 is therefore not a full language-foundation backup. The
corpus database and artifact store need their own consistent retention and
recovery plan; a restored Card can
truthfully report linked media as missing until those content-addressed bytes
are recovered separately.

Do not copy a live corpus SQLite file as a workaround because committed WAL
content may not be present in that file. Full backup v3 must use SQLite's
snapshot operation, include all required artifact/catalog/license/manifest
bytes and private decision scope, verify every digest, and restore/rebuild to
the same corpus projection digest. See [Local corpus store](CORPUS_STORE.md).

## Creating and checking a bundle

`BackupManager.create()` uses SQLite's online backup operation so committed WAL
content is included in each snapshot. It writes into a private staging
directory, fsyncs members, and publishes the completed directory by rename. It
never overwrites an existing destination.

`BackupManager.verify()` checks, before any restore:

1. the manifest digest and required private/public/Card-plane scope;
2. each database byte length and SHA-256 digest;
3. SQLite integrity, application identity, and supported schema version;
4. every event payload digest, event digest, feed sequence, previous digest,
   physical privacy partition, and export policy;
5. every public-event signature when supplied the trusted identity verifier;
6. that an event identifier does not cross the private/public boundary.

Card-plane verification additionally closes the expected tables and append-only
triggers, validates canonical event/receipt/quarantine/idempotency rows and
their column bindings, checks source-head projections, foreign keys, and SQLite
integrity. A legacy four-member backup v1 shape is detected and rejected by
this runtime; no in-place v1 migration command is claimed.

A backup with public events cannot be restored without their signature
verifier. Technical verification proves custody of bytes and ancestry; it does
not prove a linguistic claim, consent authority, or teaching effectiveness.

The supported UI-adjacent boundaries are the shared service, JSON CLI, and
authenticated loopback API. All three report backup as available and expose the
same status, create, verify, and restore-dry-run result shapes. Actual creation
requires both an idempotency key and explicit acknowledgement that the bundle
contains private plaintext. Dry-run creation needs neither and does not write a
bundle or event. A repeated create request with the same key and command returns
the original receipt instead of making another backup. Creation is serialized
across threads and processes. The bundle manifest carries the deterministic
operation identity, so a retry can recover a complete bundle left between the
filesystem publish and receipt append boundaries, including at an explicitly
selected destination.

Owner-selected destinations are resolved to their real path before use, and
that resolved path is returned in the receipt. Existing parent-directory
permissions are never changed. Dry-run performs the same structural eligibility
checks as creation, including live-database containment and unsafe backup-root
checks. Status counts only verified managed or receipt-backed bundles, orders
the latest bundle by its manifest timestamp, and exposes invalid inventory
separately. Capability and route truth degrade to `unavailable` if the managed
backup root is unsafe.

HTTP and CLI restore commands require `dry_run: true`. They verify eligibility
and report `live_databases_unchanged`; a running adapter never replaces the
databases it is serving. The replacement primitive below is reserved for a
confirmed offline lifecycle operation.

## Restore transaction

`BackupManager.restore()` follows this order:

1. verify the source bundle, both event chains, and Card-plane spool without touching live state;
2. make a separate pre-restore rollback bundle of all three current databases;
3. copy the verified source into a private staging root;
4. run supported migrations only in staging;
5. rebuild each projection twice from ordered history and require identical
   projection digests;
6. integrity-check the migrated databases and compare live/backup immutable
   Card-plane history; preserve the existing superset, install the backup
   superset, and reject conflicts or divergent histories;
7. replace the selected live database directories by rename, restoring the
   displaced directories immediately if publication of staged state fails;
8. write a recovery receipt naming the source manifest digest, rollback bundle,
   schema versions, replay counts, and deterministic projection digests.

The rollback bundle is not automatically deleted. Keep it until application
smoke checks pass, then apply the operator's retention policy. A process or
device failure at the filesystem rename boundary may leave a hidden
`.restore-displaced-*` directory; stop the service and preserve both directories
before attempting manual recovery.

## Failure handling

- `manifest_digest_mismatch` or `database_digest_mismatch`: do not restore; get
  another independently stored copy.
- `database_chain_invalid`: treat the bundle as tampered or corrupt. Do not
  repair append-only history in place.
- `signature_verifier_unavailable`: restore is intentionally blocked until the
  trusted public identity verifier is available.
- `database_schema_is_newer_than_runtime`: upgrade the application; never
  downgrade or rewrite the newer database.
- missing artifact bytes after a database restore: preserve the explicit
  `missing`/`partial` availability state and recover by expected SHA-256 digest.

Never copy one partition over the other, edit an event to make a chain pass, or
describe a local SQLite publication intent as peer-acknowledged. Recovery
preserves custody boundaries and rebuilds disposable projections; it does not
rewrite origin history.
