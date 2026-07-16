# Full-data backup v3

`hapa.language.full-data-backup.v3` is the recovery boundary for the local
language foundation. It is separate from `hapa.language.backup.v2`: v2 remains
the small plaintext owner-selected backup for the private/public event ledgers
and Card-plane spool, while v3 captures the corpus and the immutable source
custody needed to reconstruct the multilingual data plane. The v3 verifier and
restore dispatcher continue to accept v2 bundles without changing their five
member format or semantics. A v2 bundle must never be described as full data.

## Closed inventory

The manager selects bytes from explicit authorities rather than recursively
copying `STATE_ROOT`:

| Scope | Included authority |
| --- | --- |
| Corpus | One SQLite online-backup image, or an explicitly offline and checkpointed APFS clone |
| Raw/derived artifacts | Only SHA-256 objects referenced by corpus dataset files, terminal acquisition snapshots, or registered slice/current/diff/query receipts |
| Artifact metadata | The matching content-addressed metadata record for every selected object |
| Acquisition | Job and quarantine receipts; verified jobs must close every referenced raw object and include README and LICENSE roles |
| Catalogs | Closed WikiDict and evidence source catalogs supplied by the runtime |
| Projection receipts | `receipts/{slice,current,diff,query}` when those closed directories are present |
| Decision evidence | Corpus opportunity, score, triage, current-projection, and projection-metadata tables |
| Private annotation | `.age` or `.enc` custody only; plaintext is rights-blocked |

The Git source cache and empty acquisition staging directories are rebuildable
cache, not backup authority. Non-empty acquisition staging blocks publication
because it would represent a mixed/incomplete cut. Runtime locks, sessions,
bootstrap secrets, bearer tokens, identity private keys, unrelated artifacts,
and `export_class=never` media are excluded. Structured catalogs and receipts
with secret-bearing field names fail before staging.

Each content member is stored below `members/` and has an exact normalized
relative path, scope, logical byte length, SHA-256, creation-time allocated
block count, and copy method. The only other bundle entries are canonical
`manifest.json` and `manifest.sha256`. Verification requires the actual file
tree to equal that manifest set. Symlinks, hard links, FIFOs/devices/sockets,
foreign owners, mounted-path escapes, duplicate/traversal paths, missing bytes,
unexpected bytes, and changed source identities fail closed.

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

## Capacity and storage truth

Creation inventories and hashes selected source bytes before publication. A
capacity receipt records logical bytes, reported source allocation, free space,
the configured reserve, working headroom, and the accounting basis. Normal
byte/SQLite copies reserve their logical size. Insufficient capacity fails
before a stage is created. If a clone attempt must fall back, free space is
checked again against every remaining logical byte plus the reserve.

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
verified receipt. Exception cleanup removes the stage; a retry removes stale
stages only for that exact operation identity.

Restore is deliberately unavailable without explicit offline custody:

```python
receipt = manager.restore(
    created["path"],
    "/srv/hapa-language-state",
    offline=True,
    replace=True,
)
```

The bundle is deep-verified first. Restore materializes every member in a
sibling stage only after a second logical-bytes-plus-reserve capacity check,
recomputes corpus claims, verifies exact tree closure, then swaps
the whole target root with a single rename. If the install rename fails, the
displaced target is restored. Backup and target paths may not overlap. Runtime
adapters must stop the application before invoking this primitive; a live API
restore must remain dry-run only.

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
restore. The restore reproduces snapshot/import/coverage/search digests while
opportunity and decision planes remain explicitly empty.

The current-route diff/query providers and adapter parity remain separate
dependency gates. Their persisted receipts can enter the already closed
receipt scopes, but this core format must not fabricate them or call the board
Card complete before those providers and their own recovery oracles exist.
