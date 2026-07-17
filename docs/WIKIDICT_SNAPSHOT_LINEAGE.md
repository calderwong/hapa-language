# WikiDict Snapshot Diff and Lineage

`hapa_language.wikidict_lineage.SnapshotLineageStore` registers deeply
verified query providers without modifying their source rows. A registration
pins the provider receipt, semantic content digest, count, coverage digest, and
historical location. Providers already below the state root use a restorable
state-relative locator. An external absolute provider may be registered for
inspection and diffing, but full-data creation rejects that registration: an
offline restore cannot truthfully recreate an absolute path outside its tree.

`diff(from_snapshot_id, to_snapshot_id)` performs a streaming merge over
stable identities. It writes immutable NDJSON events for added, changed,
removed, and conflicted rows, plus unchanged counts and impact summaries by
language and directed pair. Changed events retain both evidence versions. A
legacy/current comparison is explicitly `model_transition_not_row_comparable`;
the runtime does not fabricate cross-model row equivalence.

Diff artifacts are stored beneath
`state/wikidict-lineage/diffs/sha256/`; their receipts and registrations are
also written to `state/receipts/diff/` for full-data v3 custody. Reruns resolve
to the same existing receipt, stale staging is recoverable, and prior
snapshots are never deleted. `resolve_evidence(snapshot_id, evidence_id)` lets
an old Card resolve its original source row or topic edge even after another
snapshot becomes active.

## Activation gate

Activation is a compare-and-swap pointer transition with a closed reason code.
Before `activate`, call `make_activation_safety_proof` with the output of
`FullDataBackupManager.verify` and a successful offline restore drill. The
proof checks that the selected snapshot registration is an exact member of
that verified backup. Registration membership is only the first check for both
provider kinds.

For `legacy_slice`, the same backup and restored-tree audits must contain the
selected content-addressed `receipt.json` and `index.sqlite3`. Full-data verify
and restore reopen the provider, recompute its content/coverage, run health and
query-plan audits, and reproduce a bounded scan/exact/pair oracle. The safety
proof embeds those exact two manifest members and the
`legacy_query_closure` digest. A registration-only legacy proof is rejected.

For `current_staged`, the audits must contain the selected snapshot
receipt/database, every bound acquisition receipt and source object, and the
successful offline `vi→ko` / `ko→vi` query oracle. The proof embeds the
deterministic provider-member list and `current_refresh_closure` digest. A
current pointer without that closure is rejected.

Prepared transitions, the active pointer, and commits are separately durable;
startup recovery finalizes a committed pointer or discards an orphan prepare.
`rollback` uses the same gate and returns to the recorded previous snapshot.
Consequently, an operator must establish the verified legacy pointer before
activating current; first-activating current with no previous pointer does not
constitute rollback evidence.

```text
PYTHONDONTWRITEBYTECODE=1 python3 -m unittest -v tests.test_wikidict_lineage
```
