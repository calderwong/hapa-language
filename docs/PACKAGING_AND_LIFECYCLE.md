# Packaging, launcher, lifecycle, and rollback

Status: verified for Prototype 0.1 on macOS  
Runtime boundary: Python 3.9+; Node 20+ for the Ed25519 identity process and
optional Hypercore peer runtime

## What the wheel contains

The `hapa-language` wheel is self-contained for the local UI, API, JSON CLI,
candidate Card catalog, schemas, human-readable documentation, and the small
Node sidecar sources. A checked-in exact-file manifest places these immutable
files under `hapa_language/_assets`; runtime lookup prefers that installed
location and uses the repository layout only in a source checkout. Direct
wheel builds cannot sweep adjacent `.env`, dump, temporary, symlink, or other
untracked files into the artifact; the gate compares every packaged asset
member with that closed manifest.

The wheel includes `sidecar/identity.mjs`, `sidecar/hypercore.mjs`,
`package.json`, and the exact `package-lock.json`. It deliberately excludes
`sidecar/node_modules` (about 214 MB on the verified workstation, dominated by
platform-specific RocksDB binaries). Ed25519 identity uses only Node built-ins
and therefore works from the clean wheel. Peer replication remains truthfully
`unavailable` until the pinned Hypercore dependencies are installed beside the
sidecar; local Cards, lessons, practice, governance, backup, and restore remain
available. A wheel never claims peer acknowledgement from the mere presence of
the sidecar source.

The build frontend is closed over exact `setuptools==58.0.4` and
`wheel==0.37.0` inputs for this prototype. `setup.py` carries complete classic
metadata and the console entry point, so the tested setuptools version does
not depend on later PEP 621 support. A release publisher should additionally
publish artifact hashes or a signed provenance statement; version pins alone
do not authenticate a package index.

## Clean installation

Build and install without consuming the checkout at runtime:

```sh
python3 -m pip wheel . --no-build-isolation --no-deps --wheel-dir dist
python3 -m venv .venv
.venv/bin/python -m pip install --no-deps dist/hapa_language-0.1.0-py3-none-any.whl
.venv/bin/hapa-language doctor
.venv/bin/hapa-language smoke
```

The clean-wheel gate verifies distribution name/version, the installed
`hapa-language` console entry point, data/web/schema/doc/sidecar assets, absence
of `node_modules`, the canonical isolated smoke, a real installed identity
mutation, and a served documentation route from outside the checkout.

## macOS launcher

Double-click `bin/Hapa Language.command` in a source checkout, or run:

```sh
hapa-language launch --open
```

The launcher starts a managed background process, opens only the clean local
URL, and reports only non-secret connection metadata. The first-party page
automatically creates or resumes its short-lived same-origin session. There is
no browser code to look up or paste, and no bearer, cookie, CSRF value, or
bootstrap secret appears in the URL, launcher JSON, runtime receipt, log,
static asset, or launcher source.

This is the standard Hapa same-machine path. `POST /session/bootstrap` accepts
no body and requires the exact loopback Host and Origin,
`Sec-Fetch-Site: same-origin`, and the first-party intent header. The browser
holds only CSRF authority in page memory; the session cookie is HttpOnly and
SameSite=Strict. Automatic bootstrap is bounded to the trusted local OS-account
model and does not claim isolation from a hostile process running as that user.

The launcher refuses non-literal-loopback hosts and a selected state root that
is a symlink or non-directory. The managed worker holds an exclusive runtime
lock and writes an owner-only `0600` receipt under
`STATE_ROOT/runtime/server.json`. That receipt contains a process ID, exact
host/port, start time, and random instance ID—no bearer, bootstrap, cookie,
CSRF value, or identity key.

## Lifecycle commands and API parity

```sh
hapa-language server status
hapa-language server bootstrap
hapa-language server stop
hapa-language server repair
```

`status`, automatic-session readiness inspection, and stop do not trust a PID
alone. They first send
an authority-free opaque instance probe to the receipt's loopback address. The
owner bearer is sent only after the exact live instance answers that challenge,
and it stays on that already-established TCP connection so a later port rebind
cannot receive authority. Protected status is then compared again. Stop is graceful;
the worker closes the HTTP server and removes only its own matching receipt.
Repeated launch reuses the authenticated live instance and issues new
non-secret readiness metadata; each browser independently creates or resumes
its session through the same-origin endpoint. `repair` acquires the runtime lock
and removes only a receipt that is still byte-for-byte the proven dead receipt;
a racing new worker survives and repair fails visibly.

Equivalent protected routes are:

| Method | Route | Result |
| --- | --- | --- |
| `GET` | `/v1/server/status` | exact live instance and bind status |
| `POST` | `/v1/server/bootstrap` | automatic same-origin browser-session readiness and clean URL; no secret |
| `POST` | `/v1/server/stop` | graceful stop for the exact supplied instance ID |

All three require bearer authority or a valid same-origin session; browser
POSTs also require CSRF. The readiness and stop commands accept closed JSON
objects. Foreground `serve` remains available for operators who want Ctrl-C
ownership; managed CLI status applies only to `launch` workers. The command
name `server bootstrap` is retained for compatibility, but it returns readiness
metadata and never generates browser authority.

## Upgrade, migration, and rollback custody

Mutable state stays under `HAPA_LANGUAGE_STATE_ROOT` or `~/.hapa-language`, not
inside either code install. The package gate initializes a profile through one
clean wheel, launches and gracefully stops that installed server, installs the
wheel into a second isolated code slot, reopens the same state, and compares
the exact stored event digest and profile. It then reopens the same state from
the original code slot and requires byte-stable equality. This proves the code
slot can change and roll back without relocating or rewriting data.

That same-version slot test does not pretend to simulate a future destructive
schema. Storage tests separately prove clean v0-to-current migration,
actionable refusal of foreign/future/inconsistent metadata, and transaction
rollback after an injected mid-migration failure. Backup tests prove that an
offline restore first creates a separate rollback bundle, migrates in staging,
verifies event chains, rebuilds projections twice to the same digest, and only
then replaces the live database directory. The rollback bundle is retained.

Before any future destructive schema version is released, its installer must:

1. stop the managed server and confirm the exact instance is gone;
2. create and verify an owner-selected pre-migration backup;
3. stage the new code separately from mutable state;
4. run migration and canonical smoke against the preserved state;
5. retain the previous code slot and rollback bundle until post-upgrade proof;
6. restore through the documented offline, verified replacement path if the
   new version fails.

Live UI/API/CLI restore remains verification-only and never overwrites open
databases.

## Verified and bounded claims

- Verified: macOS, Python 3.9.6, clean wheel, console entry point, managed
  launch/status/automatic-session-readiness/stop/repair, packaged executable `.command`, installed UI/API/docs,
  identity mutation, canonical smoke, and same-state code-slot rollback.
- Verified: mutable state and secrets remain outside Git and packaged assets.
- Bounded: Linux is supported by design but has not passed this launcher gate;
  the `.command` launcher is macOS-specific.
- Bounded: peer sync requires the pinned Node dependency install and stays
  unavailable/degraded without it; internet-scale discovery is not claimed.
- Bounded: a future destructive migration requires its own dated backup,
  migration, rollback, and release evidence.
