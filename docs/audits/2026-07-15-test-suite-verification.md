# Hapa Language test-suite verification

Date: 2026-07-15  
Board card: `hlang-test-suite`  
Repository: `/Users/calderwong/Desktop/hapa-language`  
Baseline commit: `6ab36edbb5f3148044805e2c21e5a87c5b4d3699`  
Status: verification gates green; remaining release-hardening items are listed below

## Standards and custody reviewed

This pass re-read `AGENTS.md`, the Hapa Protocol Standards, Product Requirements,
Architecture, Threat and Assumption Register, Requirements Traceability, and the
append-only `hlang-test-suite` card. The repository was already initialized and
tracked before implementation. The verification work preserves one application
core, private/public custody separation, machine-readable failures, deterministic
replay, and UI/API/CLI parity.

## Frozen evidence

| Evidence | Result |
| --- | --- |
| Full suite: `python3 -m unittest discover -s tests -t . -q` | **444 tests passed** in **90.945 s** |
| New gates: `python3 -m unittest -v tests.test_verification_schemas tests.test_verification_storage tests.test_verification_security tests.test_verification_surfaces tests.test_verification_smoke` | **15 tests passed** in **6.421 s** |
| Adjacent storage/backup/smoke: `python3 -m unittest -v tests.test_storage tests.test_backup tests.test_smoke` | **13 tests passed** in **3.082 s** |
| CLI smoke: `python3 -m hapa_language smoke` | exit 0; **79/79** steps passed; content run ID `sha256:23b920a78f9c2f8fc405489c2885fdc84f466cb5f2b141bf9914235b3c7d4307` |
| Inventory: `python3 scripts/verification_inventory.py` | 57 test files, 444 test methods, 19 schemas, 63 advertised routes |

The CLI smoke now emits the Hapa-standard outer report: `ok`, content-addressed
`run_id`, ordered `steps_results`, actual monotonic step and suite durations,
`tasks`, `downloads`, minimized `error`, and path-free `provenance`. The legacy
`checks` and `status` view remains present for compatibility. Two isolated runs
must match after removing only their actual duration fields; the run ID is derived
from that normalized evidence.

## Coverage inventory

Counts below are inventory, not line/branch coverage percentages. Categories are
purposefully non-exclusive when a file protects more than one boundary.

| Area | Dedicated files | Test methods |
| --- | ---: | ---: |
| API HTTP contracts | 8 | 40 |
| CLI contracts | 2 | 16 |
| Sync and real Hypercore | 6 | 61 |
| Security/privacy core | 7 | 36 |
| New verification gates | 5 | 15 |

Named-test inventory after this pass:

| Requirement signal | Test methods | Files |
| --- | ---: | ---: |
| Replay/idempotency | 30 | 25 |
| Authentication/session/CSRF | 26 | 19 |
| Privacy/consent/canary | 38 | 30 |
| Tamper/quarantine/malformed | 24 | 14 |
| Schema/contract | 29 | 22 |
| Migration/legacy | 5 | 3 |
| Determinism/permutation/convergence | 20 | 16 |

The inventory script reports four schema filenames without literal mentions in
older tests. This is no longer an execution gap: the new schema gate discovers
all 19 `*.schema.json` files dynamically, checks their closed top-level contract,
unique IDs, Draft 2020-12 declaration, exact required/property sets, and resolves
every local and cross-file JSON Pointer (more than 100 references).

## High-value controls added

### Migration safety and replay

- Existing partitions are preflighted through an immutable read-only connection
  before either partition is created or before normal `connect()` can enable WAL
  or change permissions.
- A nonzero foreign `application_id`, a newer `user_version`, a future migration
  row, or inconsistent migration history raises an actionable `StorageError`.
- Refusal tests compare database bytes, modes, and the complete sidecar/file set
  before and after; they prove no relabel, downgrade, WAL creation, or chmod.
- New databases and owned version-zero databases migrate to version one; unrelated
  tables survive; reopen does not rewrite the migration receipt.
- Schema statements execute individually inside `BEGIN IMMEDIATE`; the code does
  not use `executescript`, whose implicit commit would defeat atomicity.
- A failpoint after schema DDL proves byte-exact rollback to the owned v0 file,
  unchanged metadata, and no partial Hapa tables.
- Four logical projection revisions with regressing wall clocks converge across
  all 24 arrival permutations and remain identical after projection rebuild.

### Schema and deterministic property gates

- All ten external mapping types are accepted, deep-copied, and preserved.
- Case, whitespace, deprecated `same_as`, empty, null, and numeric mapping-type
  mutations fail with exact code/path diagnostics.
- Event tamper mutations assert specific digest, ancestry, type, and privacy error
  codes without echoing private canaries.

### Auth, privacy, tamper, and failpoints

- Browser session revocation now has an exact `session_revoked`/401 regression.
- Every prohibited public key is tested case-insensitively under nested object/list
  paths, alongside exact canary paths and safe near-misses.
- An injected projection failure proves the event transaction rolls back cleanly,
  produces no quarantine fiction, survives reopen, and allows one clean retry.

### API and CLI parity

- All 63 advertised HTTP operations (26 GET, 37 POST) map to a parseable CLI
  surface, including the intentionally out-of-band browser bootstrap mapping.
- All 27 advertised mutations are inventoried; every CLI mutation other than the
  same-origin browser session exchange exposes idempotency and dry-run controls.

## Remaining gaps and priority

No remaining P0 was found inside the implemented `hlang-test-suite` verification
slice: the broad suite, migration refusal/rollback, deterministic smoke, auth,
privacy, tamper, replay, schema-reference, and declared surface gates are green.

P1 release-hardening work remains:

1. Pin optional test dependencies and CI profiles for line/branch coverage,
   Draft 2020-12 metaschema/instance validation, and generative state-machine
   properties. The current repository intentionally has no `coverage`,
   `jsonschema`, or `hypothesis` dependency and no multi-version CI matrix.
2. Generate a live mutation matrix over all 27 advertised HTTP mutations: auth,
   CSRF, idempotent replay, changed-payload conflict, dry-run non-write, and exact
   error JSON. The new parity gate proves declaration and CLI reachability, not
   every runtime command body.
3. Add a clean-build/install subprocess test of the `hapa-language` console entry
   point on the supported Python/Node matrix. Current CLI tests invoke `main()`
   in-process.
4. Add requirement fixtures for ranked parser alternatives/plugin provenance,
   separate word/form versus construction mastery, and an explicit pragmatic,
   affective, embodied, expression, residual, and optional-NSM meaning-layer
   round trip.
5. Before a future destructive schema version, add an owner-visible pre-migration
   backup receipt. Version zero to one is additive and is now atomic, but T-12's
   future upgrade backup obligation remains.
6. Follow up the clock-regression test beyond its current single-feed lineage case:
   same-version deterministic ties, restart/rebuild parity, and representative
   lesson/practice/governance consumers of `_latest_states`. The new storage test
   deliberately stays below that service boundary and does not duplicate it.
7. Resolve the cross-card noninterference finding from the offline recovery audit:
   an unrelated private `sync_init` receipt currently changes recommendation
   snapshot/projection digests even when recommendation order is unchanged.

Several older negative tests still assert only an exception class. The new gates
use exact error codes/paths at the migration, auth, schema mutation, privacy, and
tamper boundaries; future edits should migrate remaining broad `assertRaises`
sites toward the same actionable standard.

## Evidence hashes

| File | SHA-256 |
| --- | --- |
| `hapa_language/storage.py` | `390352c56f9eaa9fee3684a8ff1fd7dead1718e04d049625a36887a26e13c41d` |
| `hapa_language/smoke.py` | `c0a6b56a69ccfe05554c782fc165ef13e526fe4f035e2ef05434a73ae997a967` |
| `tests/test_smoke.py` | `4408d3470c98b29a886f3649950d25673b4ae50205e1577300dc7d77d73fb7c5` |
| `tests/test_verification_schemas.py` | `88388edc0d59f5a66d55301bb1b81f6ef0d6dd61f7ade18deacd2ced7046cab4` |
| `tests/test_verification_storage.py` | `d187766d7b23dee2e720ecdbe7c08b4eee75ef4632b26d1b802500a355b47a2c` |
| `tests/test_verification_security.py` | `ac8c9d73bc9fc510ebac3a492946f62180e2b04ff9791330e51d98947316d3b4` |
| `tests/test_verification_surfaces.py` | `112c257e307d0b531bd22f8f164d8a78388c3f0ae82e3d81e8d4eb8238b436cd` |
| `tests/test_verification_smoke.py` | `8418759ee200a97e9218114b20f027531c9dced578c067ca23ea8b3fa7d5d7ad` |
| `scripts/verification_inventory.py` | `16eea9af525aae7664ab10c4cb42354f1466909b71ea8173e49adc8781da9a59` |

These hashes freeze the uncommitted verification evidence at the time of this
audit. Re-run the inventory and test commands after any subsequent integration.
