# WikiDict Catalog-Driven Language Expansion

`hapa_language.wikidict_expansion` is the only planning path for adding a
language to the shared legacy slice topology. It has no built-in six-language
list and requires no English pivot.

An expansion catalog closes:

- the base-registry digest and unchanged truth boundary;
- each candidate's pinned source, rights evidence, and freshness state;
- exact repository, artifact, and complete directed-topology records;
- fetch, staging, import, query, diff, backup, time, and pair budgets.

`ExpansionPlanner.plan()` emits programmatic stages for plan, fetch, import,
seal, query, diff, full-data backup, and separate activation review. It uses
typed states for unsupported sources, missing target repositories, partial
trees, stale or unknown freshness, unverified/restricted rights, and capacity
failure. Unknown language tags remain `unsupported_language`; nothing is
invented and activation is always false.

`materialize_registry()` accepts only catalog-backed routes that cleared the
source, rights, and capacity gates. It also requires a measured post-import
acceptance oracle. Budget estimates can never become physical row or byte
claims. The merged result is passed through the existing generic
`validate_slice_registry`, including complete N-language topology checks.

Expansion plan receipts are written under `state/receipts/diff/` so the same
full-data v3 backup path covers them. The next runtime entry points recorded in
each plan are `WikidictAcquisitionManager.acquire_catalog_from_managed_cache`,
`WikidictLegacyImporter.import_job`,
`WikidictSliceProjector.seal`, `LegacyQueryIndexBuilder.build`,
`SnapshotLineageStore.diff`, and `FullDataBackupManager.create`.

```text
python3 -m unittest -v tests.test_wikidict_expansion
```
