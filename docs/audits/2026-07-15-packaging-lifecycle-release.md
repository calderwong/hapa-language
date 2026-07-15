# Prototype 0.1 packaging and lifecycle release audit

Date: 2026-07-15  
Scope: board card `hlang-desktop-package`  
Platform: macOS, Python 3.9.6  
Result: pass with peer-runtime dependency boundary retained

## Release result

The Python wheel now carries the UI, candidate Card data, schemas,
documentation, and the pinned sidecar sources/lock. All runtime paths resolve
from installed package assets rather than assuming a repository checkout. The
same-origin service serves both Neoblade assets and closed, top-level Markdown
documentation routes.

The installed console entry point supports a managed background lifecycle:
launch, authenticated exact-instance status, one-time bootstrap renewal, and
graceful stop. `bin/Hapa Language.command` is executable on macOS and delegates
to that lifecycle without embedding authority or placing it in a URL.

## Verification

Focused package/lifecycle/security run:

```text
PYTHONWARNINGS=error::ResourceWarning python3 -m unittest \
  tests.test_lifecycle tests.test_packaging tests.test_cli \
  tests.test_api_contract tests.test_web_security \
  tests.test_verification_surfaces

Ran 36 tests in 25.834s
OK
```

Post-review complete suite:

```text
PYTHONWARNINGS=error::ResourceWarning python3 -m unittest discover -s tests -q

Ran 522 tests in 118.030s
OK
```

The performance contract was also rerun alone after the full-suite load probe:
7 tests passed in 10.403 seconds.

The warning-as-error gate proves the managed worker's startup pipe is closed
and a child started by the current process is retained and reaped on stop.

The clean-wheel test performs all of these checks from a temporary directory
outside the checkout:

1. assert the local no-isolation build uses the exact declared frontend
   versions, then build the wheel;
2. assert wheel distribution name `hapa-language`, version `0.1.0`, and the
   `hapa-language = hapa_language.cli:main` console entry point;
3. assert the installed asset set exactly equals the checked-in closed
   manifest, covering data, web, schemas, docs, launcher, and sidecar sources;
4. assert no `node_modules` member exists;
5. install into an isolated target and run the installed console entry point;
6. run the canonical isolated smoke successfully;
7. serve `/docs/PRODUCT_REQUIREMENTS.md` through the installed API;
8. create a real signed private profile through packaged `identity.mjs`;
9. launch and gracefully stop the installed managed server;
10. install a second code slot, reopen the same state, and compare the exact
    private event digest and profile;
11. reopen from the original slot and require the same exact values.

The lifecycle test also proves `0600` receipt mode, no bootstrap in the receipt
or URL, a fresh non-reused bootstrap, authenticated instance equality, receipt
removal after stop, idempotent already-stopped behavior, and refusal of a
symlinked selected state root before receipt or secret access.

Adversarial lifecycle regressions additionally prove that a stale listener
receives only an authority-free opaque probe and never the bearer, and that a
receipt replacement between stale inspection and repair is preserved because
compare/remove occurs under the lifecycle lock.

Two connection-identity regressions pin the probe-to-authority boundary: a
valid HMAC probe and protected request must use one `HTTPConnection` instance,
while a socket that closes after returning a valid proof causes immediate
instance rejection without loading or sending bearer authority and without a
second connection attempt.

## Migration and rollback evidence

The package slot swap proves mutable data is independent of code and survives
a tested install/reinstall/rollback sequence. Existing storage and backup gates
provide the destructive-boundary proof that is not fabricated by a
same-version wheel test:

- `tests.test_verification_storage` proves clean migration, future/foreign and
  inconsistent-history refusal, unchanged reopen metadata, and transaction
  rollback after an injected mid-migration failure.
- `tests.test_backup` proves verified pre-replacement rollback backup, staged
  migration, signature/chain validation, twice-identical projection rebuild,
  atomic database-directory replacement, and retained rollback custody.

No future destructive schema version is claimed by this audit. It must receive
its own dated pre-migration backup and rollback evidence.

## Security and custody review

- Managed runtime receipts contain only schema, instance ID, PID, loopback
  host/port, and start time. They contain no bearer, bootstrap, cookie, CSRF,
  key, or private learner content.
- Status/bootstrap/stop prove an authority-free opaque instance challenge
  before sending owner-only bearer authority on that same established TCP
  connection, then compare protected status; PID liveness alone is
  insufficient.
- Lifecycle API routes retain the existing bearer/session, same-origin, and
  CSRF controls. Stop accepts only an exact `instance_id` object.
- Documentation routing accepts only one top-level `.md` basename and cannot
  traverse into arbitrary files.
- Mutable databases, secrets, runtime locks/receipts, and backups remain under
  the selected state root and are never wheel members.

## Bounded residuals

- The verified launcher is macOS-specific. Linux remains supported by design
  but unverified; Windows is not claimed.
- Packaged Ed25519 identity needs Node 20+, as already stated in the runtime
  contract. It uses Node built-ins and does not need `node_modules`.
- Hypercore/Hyperswarm need their pinned Node dependency installation. The
  214 MB workstation `node_modules` tree is excluded rather than shipped as an
  opaque, platform-specific payload; peer sync truthfully reports unavailable
  without it.
- Exact build pins improve reproducibility but do not authenticate a package
  index. Published artifacts still need hashes or signed provenance.
- The accepted T-01 operator-paste boundary intentionally overrides the
  general protocol summary's automatic-bootstrap recommendation. Automatic
  first-navigation injection was reviewed and not adopted because a local
  process could race the intended browser claim.
