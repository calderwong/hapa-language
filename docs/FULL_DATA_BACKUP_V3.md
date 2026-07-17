# Full-data backup v3

`hapa.language.full-data-backup.v3` is the recovery boundary for the local
language foundation. It is separate from `hapa.language.backup.v2`: v2 remains
the small plaintext owner-selected backup for the private/public event ledgers
and Card-plane spool, while an expanded v3 includes those same authoritative
application snapshots alongside the corpus and immutable source custody needed
to reconstruct the multilingual data plane. The duplication is deliberate:
v2 is the light recovery primitive; v3 is the closed whole-state cut. The v3
verifier and restore dispatcher continue to accept v2 bundles without changing
their five-member format or semantics. A v2 bundle must never be described as
full data.

Expanded v3 bundles truth-label themselves as
`plaintext-owner-selected-copy`, `contains_private_data=true`. They are not
encrypted archives. The private event ledger, public event ledger, Card-plane
spool, and local-private data-foundation jobs are owner-selected plaintext
custody. Private annotations remain a separate encrypted-only scope. An older
v3 bundle created before application-state closure remains verifiable and is
reported as `legacy_v3_not_included`; verification never pretends that it
contains missing event history. Such a bundle cannot satisfy a current create
idempotency replay; the operator must choose a new destination for the expanded
cut.

A v3 manifest created before registered-current closure also remains readable
and is reported as `legacy_v3_not_included` for that audit. It cannot authorize
a `current_staged` activation because it has no provider-member closure or
restored vi↔ko oracle.

Likewise, a v3 manifest created before registered legacy-query closure remains
readable and reports `legacy_v3_not_included` for that audit. It cannot
authorize a `legacy_slice` activation. A registration receipt without the
provider's exact restored database is lineage metadata, not recoverability.

## Closed inventory

The manager selects bytes from explicit authorities rather than recursively
copying `STATE_ROOT`:

| Scope | Included authority |
| --- | --- |
| Corpus | One SQLite online-backup image, or an explicitly offline and checkpointed APFS clone |
| Private/public event ledgers | Online SQLite snapshots at `database/private.sqlite3` and `database/public.sqlite3` using the hardened Storage/v2 path and chain audit |
| Card-plane spool | Online SQLite snapshot at `card-plane/outbox.sqlite3`, including an exact empty spool when no Card events exist |
| Raw/derived artifacts | Only SHA-256 objects referenced by corpus dataset files, terminal acquisition snapshots, or registered slice/current/diff/query receipts |
| Artifact metadata | The matching content-addressed metadata record for every selected object |
| Acquisition | Job and quarantine receipts; verified jobs must close every referenced raw object and include README and LICENSE roles |
| Catalogs | Closed WikiDict and evidence source catalogs supplied by the runtime |
| Projection receipts | `receipts/{slice,current,diff,query}` when those closed directories are present |
| Registered legacy query | For every state-relative `legacy_slice` registration: the exact content-addressed `receipt.json` and `index.sqlite3` for either the v1 or runtime-profile-addressed v2 provider |
| Registered current refresh | For every state-relative `current_staged` registration: its deeply verified content-addressed `graph.sqlite3` and snapshot receipt, plus the exact acquisition receipt and source object selected by every artifact and dumpstatus binding |
| Decision evidence | Corpus opportunity, score, triage, current-projection, and projection-metadata tables |
| Data-foundation jobs | Direct canonical JSON receipts only from `data-foundation/jobs`; nested or caller-selected job roots are rejected |
| Opportunity evidence index | One online SQLite snapshot at `data-foundation/opportunity-evidence.sqlite` when that fixed managed index exists |
| Private annotation | `.age` or `.enc` custody only; plaintext is rights-blocked |

The Git source cache and empty acquisition staging directories are rebuildable
cache, not backup authority. Non-empty acquisition staging blocks publication
because it would represent a mixed/incomplete cut. Runtime locks, sessions,
bootstrap secrets, bearer tokens, identity private keys, unrelated artifacts,
and `export_class=never` media are excluded. Structured catalogs and receipts
with secret-bearing field names fail before staging.

Current-refresh custody is registration-driven. The manager does not recurse
over `wikidict-current-refresh` and does not include unregistered snapshots,
unrelated objects, partial downloads, locks, quarantine, or build staging. A
registered provider must use the canonical state-relative semantic address.
Its snapshot receipt and database are deeply verified before selection. For a
production snapshot, that transitively selects exactly six dated dumpstatus
receipts and objects plus 18 SQL artifact receipts and objects. A synthetic
fixture retains its truthful 18-artifact/no-dumpstatus shape and cannot be
mistaken for a production closure.

The manifest's `current_refresh_closure` binds each registration, provider
member, acquisition member, semantic digest, and record count. Verification
reopens the immutable database and rehashes its logical semantics, revalidates
each acquisition receipt against its object bytes, and runs bounded offline
`vi→ko` and `ko→vi` query oracles. Restore repeats the same closure and both
query oracles against the sibling stage and again after the installed-tree
rename. Rehashing an outer manifest therefore cannot hide a changed current
database or source object.

Legacy-query custody is also registration-driven. The manager never recurses
over query staging or unregistered indexes. A recoverable registration must use
the canonical state-relative v1 or v2 content address; an external absolute
registration blocks creation because restoring it would preserve a pointer to
bytes outside the restored tree. Before selection, `LegacySnapshotIndex`
rechecks the exact two-member layout, receipt, schema, SQLite metadata,
database bytes, logical content digest, row count, coverage, health, and query
plans. The manifest's `legacy_query_closure` binds those two members and a
bounded two-page/exact/pair query oracle. Verification, staged restore, and
installed restore rederive the same oracle. A coherently rehashed outer
manifest cannot make a changed provider database agree with its embedded
receipt.

Each content member is stored below `members/` and has an exact normalized
relative path, scope, logical byte length, SHA-256, creation-time allocated
block count, and copy method. The only other bundle entries are canonical
`manifest.json` and `manifest.sha256`. Verification requires the actual file
tree to equal that manifest set. Symlinks, hard links, FIFOs/devices/sockets,
foreign owners, mounted-path escapes, duplicate/traversal paths, missing bytes,
unexpected bytes, and changed source identities fail closed.

The application databases, jobs, and evidence index have no caller-supplied
root override. Their only authority is the selected Hapa state root. Storage
and Card-plane snapshots reuse the existing fail-closed online snapshot and
semantic audit code. Job verification re-derives the job and result digests,
checks its custody pair, rejects secret-bearing fields, and requires the closed
managed schema. Evidence-index verification checks SQLite integrity, foreign
keys, application/schema identity, the exact table/index/trigger fingerprint,
metadata singleton and mode/catalog binding, canonical record JSON, denormalized
column bindings, every record digest, the production catalog/rights validators,
and the complete content digest. A
coherently rewritten outer manifest cannot hide an invalid inner job or index.

Before mutation, the capacity-control root is checked in both containment
directions against the selected state, every configured external catalog and
registry, acquisition-receipt root, private annotation root, backup
destination, restore bundle, and restore target. Configured external catalogs,
receipt trees, and private-annotation files are included as exact backup
members and reverified during staged and installed restore; registered provider
databases and their authorities are likewise included from their closed
state-relative custody rather than treated as rebuildable local state.

The artifact audit re-derives metadata record identities, policy, availability,
object size, and digest. The acquisition audit re-derives receipt and snapshot
digests, source/Git/path metadata bindings, CC0 custody, and README/LICENSE
closure. Rewriting the outer manifest is therefore insufficient to conceal an
inner receipt or metadata mutation. These unkeyed digests prove integrity and
internal lineage, not independent authenticity of the original publisher.

## Corpus recovery claims

The manifest records separately digestible, typed SQLite table planes:

- snapshot: datasets and dataset files;
- import: import authorities, runs, file imports, and exact source rows;
- QA: QA runs, namespace quarantine, anomaly facts, and reciprocal facts;
- coverage;
- search: titles, aliases, observations, edges, and rejects;
- opportunity; and
- decision: scores, triage inputs, the current projection, and projection
  metadata.

Every plane records a SHA-256, row count, and explicit `empty` boolean. At the
M7 dependency point, opportunity and decision planes may be legitimately empty;
the exact empty digest and zero count preserve that truth. A later populated
parity gate must not reuse this exception. Bundle verification and staged/final
restore recompute the complete claim set from a read-only immutable SQLite view.

The private/public Storage databases are audited independently from the corpus:
event envelopes are re-derived against columns, per-feed chains and partition
policy are checked, optional configured public signature verification is
preserved, and event IDs may not cross the privacy partitions. The Card-plane
audit checks its exact immutable schema and all event/receipt bindings. Restore
repeats these audits against the staged tree and the installed tree. This is
what preserves opportunity curator history as authority: the corpus decision
tables are a rebuildable view, while the private event ledger is the durable
append-only source.

## Capacity and storage truth

Creation inventories and hashes selected source bytes before publication. The
large-foundation logical-size policy has an explicit 256 GiB default and
absolute supported ceiling. This replaces the former 64 GiB inventory ceiling,
which was too small for a 49.6 GB canonical cut plus registered query-provider
bytes. The ceiling bounds accidental inventory growth; it is never interpreted
as free disk space. The service and CLI use this safe default without a hidden
operator override, and reject programmatic overrides above 256 GiB.

The v3 capacity receipt records the measured logical-byte estimate, configured
and absolute ceilings, whether the estimate is within the ceiling, volume
total, immediately free, optional important-usage/reclaimable capacity, the
logical byte-copy peak, a 64 GiB untouched reserve, its safety guard, aggregate
reserved peak before and after admission, measurement/expiry, and the digest
of the actual shared reservation. A successful receipt has
`rejection_reason=null` and `shared_reservation_recorded=true`. A ceiling or
live-capacity failure raises before staging and attaches the corresponding
blocked receipt to the internal error. Adapter errors remain path- and
capacity-detail-minimized. Older valid v1 and v2 capacity receipts remain
verifiable.

V3 embeds the complete closed admission receipt alongside its digest. Offline
verification recomputes that digest, validates the receipt's exact field set,
device binding, numeric and aggregate arithmetic, lease window, and the exact
reclaimable formula, then compares the capacity projection back to the bound
receipt. An arbitrary self-chosen 64-hex value is not evidence. The required
`reservation_receipt_authority_scope` value is
`embedded_receipt_self_consistency_only_not_live_ledger_or_operation_authority`.
That limit is normative: a party able to rewrite the receipt and outer manifest
can create a different self-consistent receipt. Offline verification proves the
embedded closure only; it does not prove that the admission occurred, that the
named operation held the lease, or that the receipt exists in the local device
ledger. Those facts require live trusted-ledger/operation evidence outside the
portable bundle.

Every copy strategy reserves the complete logical byte-copy worst case, so an
APFS clone fallback cannot escape aggregate admission. On macOS, a consistent
important-usage measurement may cover that peak only while immediately free
space independently preserves the untouched reserve plus its guard. Neither
the 256 GiB logical ceiling nor a purgeable-space UI label substitutes for
this live destination-device measurement.

Storage truth has three non-interchangeable states:

- `same_device_copy_not_device_loss_protection`;
- `distinct_device_observed_independence_not_attested`; or
- `independent_storage_operator_attested_distinct_device_observed`.

Different device IDs are observed evidence, not an operator attestation by
themselves. An independent-storage claim requires the explicit intent and a
different observed device. APFS clones are always same-device copy-on-write
custody and are never labeled independent.

On macOS, `copy_strategy="auto"` may use `/bin/cp -c` for a same-device APFS
clone. Corpus cloning additionally requires `source_offline=True`. The manager
uses SQLite to truncate/checkpoint the WAL, rejects a busy or nonempty WAL cut,
then verifies a different inode, exactly one link, complete bytes, and SHA-256.
The clone survives deletion of the source pathname because it is not a hard
link, but it does not protect against device loss. If cloning is unavailable,
`auto` safely rechecks capacity and uses byte/SQLite copy; an explicit
`apfs_clone` request fails rather than silently changing strategy.

Allocated byte values use the filesystem's reported file blocks and are not a
claim about unique APFS extent ownership. Logical bytes remain the portable
content measure.

## Atomic create and offline restore

Core usage is intentionally explicit:

```python
from hapa_language.full_data_backup import FullDataBackupManager

manager = FullDataBackupManager(state_root)
created = manager.create(
    "/Volumes/HapaBackup/language-foundation-v3",
    operation_id="foundation-2026-07-16",
    storage_intent="independent_storage",
    copy_strategy="auto",
    source_offline=False,
)
verified = manager.verify(created["path"])
```

Creation uses an operation-specific same-parent stage, fsyncs member/control
files, verifies the staged bundle, publishes with one rename, and fsyncs the
parent. Repeating the same operation and destination returns the already
verified receipt. Exception cleanup removes its captured identity-bound stage.
A retry does not delete a prefix-shaped stale stage because older stages have
no durable ownership marker; `stale_stage_ownership_unproven` requires explicit
operator triage.

The destination rename is still provisional: a forced post-publication guard
and durable reservation close occur before create returns success. Failure at
either point moves the bundle back to its operation stage and strictly removes
it. If rollback or release also fails, the raised error retains the original
typed code and separate typed cleanup evidence.

The multi-database cut is ordered around write causality. Canonical JSON job
receipts are inventoried first; the corpus snapshot is taken before the
authoritative event-ledger snapshots, so an in-flight curator write can leave
the ledger equal to or newer than its disposable corpus projection, never the
reverse. The opportunity index is then captured with SQLite's online backup
API. SQLite snapshots remain transaction-consistent individually; v3 does not
claim a cross-database transaction that SQLite cannot provide.

Restore is deliberately unavailable without explicit offline custody:

```python
receipt = manager.restore(
    created["path"],
    "/srv/hapa-language-state",
    offline=True,
    replace=True,
)
```

The bundle is deep-verified first. Restore reserves the target device, then
materializes every member in a sibling stage with bounded cooperative checks,
recomputes corpus claims, and verifies exact tree closure. Every directory
transition is a same-parent macOS `renameatx_np(RENAME_EXCL)` through one pinned
parent descriptor. Even an empty destination that appears at the syscall is
preserved and produces a route-specific conflict. An unavailable primitive or
unsupported filesystem fails closed; restore never falls back to
check-then-rename or overwrite-capable `rename`. Source identity is checked
before and after each move, without claiming an atomic compare-by-inode rename.
Every idempotent restore path, including a committed-marker verification-only
retry, captures the verified target directory identity, checks it again after
closure verification and immediately before success, and includes a final target
receipt; a replacement returns typed no-action manual-reconciliation evidence
rather than inheriting an idempotent result.

The displaced target is retained until every audit of the installed corpus,
application ledgers, opportunity index, managed jobs, current snapshot, and
legacy query provider succeeds. An install or post-install audit failure
restores the displaced target and retains the failed new tree as identity-bound
manual cleanup debt. A pre-install failure likewise retains its exact stage
instead of recursively deleting a pathname after a separate identity check.
Backup, restore target, and shared capacity-control paths must be mutually
disjoint. Runtime adapters must stop the application before invoking this
primitive; a live API restore must remain dry-run only.

After the final installed audit, restore performs a forced capacity check and
durably closes its reservation while the displaced old tree is still retained.
It then publishes and parent-fsyncs the `committed` marker before acknowledging
in-memory completion. A commit-marker failure returns the marker to `installed`
and rolls the installation back to the exact displaced target. `prepared` with
the exact original target recovers without displacement; `displaced` with the
exact old tree and an absent target restores it; and `installed` without durable
commit quarantines and retains the identity-bound new closure after the old
target is back. A completed `prepared`, `displaced`, `installed`, install-
failure, or rollback recovery appends a closed retained state to the same
journal. A no-replace conflict before that transition leaves the active journal
and both contested directory names untouched. Neither case unlinks the journal.
Every readable-marker exit returns one no-action custody matrix for the target,
the journal, and every recorded or visibly contested restore tree. Marker
transition failures use the actual transition error as the evidence code, retain
the intended recovery code separately, and include the target receipt. Returned
evidence also includes expected marker/tree device/inode identities, target
semantics, `automatic_cleanup=false`, and an explicit manual-action/retry
boundary. A retained tree reports stable-rechecked apparent and allocated bytes
when it remains identity-bound and measurable; committed cleanup refreshes that
measurement after journal publication. If a canonical target, tree, or marker
name is missing or replaced, its actionable `path` is `null`; the canonical path
and observed replacement identity are separate fields, and detached custody is
reported as `name_detached_or_replaced_location_unknown` rather than attributing
the expected inode to the replacement path. A visible journal whose identity was
not returned by its publisher is likewise untrusted and never makes the overall
receipt identity-bound.

macOS/POSIX provides no atomic compare-and-recursively-delete operation. A
committed restore therefore never automatically deletes the displaced old tree:
it revalidates and measures the exact device/inode-bound tree without following
symlinks, repeats the complete name/identity/size inventory to detect concurrent
mutation, keeps both that tree and the durable marker, and returns
`committed_with_retained_rollback` with
`restore_displaced_retained_manual_cleanup_required`. The receipt exposes the
retained path, device/inode, entry count, apparent and allocated bytes, and
states that manual operator action is required. The old target existed in the
admission measurement; the new verified restore closure is the reserved
increment, so retention is visible rather than a hidden peak claim. A name or
identity change during measurement is preserved and reported as typed cleanup
debt; the expected identity and observed canonical identity remain distinct,
unmeasurable byte fields are `null`, and it never triggers recursive deletion of
the replacement. After manual removal of the displaced tree, the still-retained
journal is returned as `committed_with_retained_marker`, with its own identity
and byte length plus the `idempotent_verification_only` retry rule; it is not
misreported as complete.

Restore control markers are owner-private, single-link append-only journals.
Initial creation is atomic no-replace; every state transition is a digest-linked
record appended through the already-validated descriptor under an exclusive
lock. New writers use restore-debt schema v3, whose `retry_mode` separates
ordinary active recovery (`normal`), verified committed-state rechecks
(`idempotent_verification_only`, with `retry_permitted=true` only while the
final target identity remains bound), and closed failure states that require
operator reconciliation
(`manual_reconciliation_required`, with `retry_permitted=false`). Legacy v1 and
v2 journals remain readable for their representable states. Validation
closes the schema/state/identity matrix before recovery dispatch: malformed or
unhashable state values, invalid marker digests, unsupported legacy terminal
states, and missing identities are all returned as
`restore_cleanup_debt_marker_invalid` with untrusted target/tree/marker custody,
never as an assertion or container-type exception. The canonical name is checked
again after durability. If another writer
replaces it, the replacement is left untouched and the operation reports
`operation_marker_identity_drift` with retained-artifact evidence for explicit
operator reconciliation. When the terminal evidence append encounters the same
drift, the top-level code can be `restore_failure_cleanup_failed`; its
`original_error_code`, `cleanup_error_code`, and unchanged retained-artifact
evidence preserve both marker-drift causes. Detached evidence never presents the
replacement's canonical path as the expected marker's safe path. Restore
recovery contains no marker unlink or tree `rmtree` call. The strict recursive
cleanup used by backup creation is a separate path and is not used by restore
recovery.

For snapshot activation, create the backup only after registering the provider.
`SnapshotLineageStore.make_activation_safety_proof` requires the backup
verification and restore receipt to contain the same provider closure. A
current proof binds its snapshot database/receipt and every acquisition member;
a legacy proof binds its exact query database/receipt. Registration JSON alone
does not authorize either kind. The legacy registration and its verified
provider proof must remain in the cut so rollback has an actual previous
pointer.

## Real historical restore evidence

The frozen six-language WikiDict foundation has one dated real recovery
receipt. Backup
`urn:hapa:language:full-data-backup:654c8e21-a3fe-4f40-a1b9-9b38d67bd0f1`
has control-manifest SHA-256
`7cf9ddf6b99f45e396f1f61bc998da3a58d98f407adc3c245bbe28795f9a9b9a`,
72 members, and 49,630,505,512 logical bytes. All 72 creation methods are APFS
clones and the storage receipt is
`same_device_copy_not_device_loss_protection`.

Restore fully verified every member and inner authority before creating its
stage, materialized an exact isolated tree offline, matched staged and
installed corpus/application/index/job audits, and then passed a separate deep
read-only historical-oracle requery with zero mismatches. A first attempt
against root-owned `/private/tmp` was safely rejected as
`foreign_directory_owner` before staging; the successful attempt used a new
owner-only parent. After all verification readers closed and before the final
audit seal, the exact restore target and that parent were deleted and
independently observed absent; the backup bundle remains retained.

This bundle is the older valid v3 shape. Its application recovery audit is
`legacy_v3_not_included`; event ledgers, the Card-plane spool, opportunity
index, and managed data-foundation jobs are absent. It contains the historical
snapshot/import/QA planes and current-capacity debt receipts, not a current
snapshot. It also predates `legacy_query_closure`; query registration receipts
in the 49.6 GB bundle do not imply that registered provider databases were
included. The receipt therefore proves historical canonical-corpus
recoverability only and cannot authorize query-provider activation.
It does not prove independent-device disaster recovery, freshness, complete
application recovery, expression absence, translation equivalence, Card
readiness, or teaching acceptance. See the
[dated machine and prose audit](audits/2026-07-16-wikidict-full-data-backup-restore.md).

This dated bundle is an owner-selected external destination. It is not under
the Data Foundation service's derived managed-backup root, so live status does
not list it; that UI/CLI projection remains `not_present` until a separate
service-managed create operation succeeds.

## Bounded evidence

The focused suite uses only synthetic bytes and never copies the production
WikiDict/corpus state:

```sh
PYTHONPYCACHEPREFIX=/private/tmp/hapa-language-pycache \
python3 -W error::ResourceWarning -m unittest tests.test_full_data_backup
```

It proves an exact inventory, capacity and storage truth, idempotence/stale
cleanup, online SQLite snapshot, APFS clone/fallback boundaries, v2 dispatch,
semantic rehash resistance, secret/rights exclusion, symlink/hardlink/FIFO/
traversal/missing/extra/tamper rejection, and destructive network-disabled
restore. The baseline restore reproduces snapshot/import/coverage/search
digests while opportunity and decision planes remain explicitly empty. A
second populated journey preserves two local-private opportunity decisions,
deletes and rebuilds the disposable decision projection from the restored
ledger, requeries restored sense/usage/alignment evidence, verifies the managed
job receipt, and proves coherently rehashed job or index tamper still fails
closed.

The focused lineage integration additionally builds a bounded six-language
current fixture, registers it, creates and verifies v3, restores it offline,
reopens the provider from the restored registration, requeries both Vietnamese–
Korean directions, binds activation to all 38 fixture provider members, and
proves a coherently rehashed current-database mutation still fails closed. The
same integration backs up registered legacy v1 and compact-v2 providers,
repeats their offline query oracles in staged and installed trees, binds legacy
activation to the exact two provider members, rejects a registration-only
proof, rejects external absolute provider custody, and proves a coherently
rehashed legacy-database mutation still fails closed. These are recovery-
mechanism fixtures only; production still requires a new closed backup
containing the selected real provider and, for current, the real 24-record
acquisition and measured build receipt.
