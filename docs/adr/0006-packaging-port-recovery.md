# ADR 0006 — Packaging, port, and recovery

Status: accepted  
Date: 2026-07-14

## Context

The Hapa ecosystem has many local services. The app needs predictable startup, clean shutdown, diagnostics, upgrades, and rollback without repository-local state.

## Decision

Bind to `127.0.0.1:8893` by default after verifying no local listener or Hapa registry claim on 2026-07-14. Permit environment overrides and refuse a silent fallback to a different port. Provide launcher, status, doctor, smoke, stop, backup, restore, and migration commands. Create a pre-migration backup, use atomic configuration writes, and retain the prior database until post-upgrade smoke passes.

Prototype 0.1 is verified on macOS. Linux is supported by design but remains truth-labeled unverified until exercised. Windows is not claimed.

## Consequences

Operators get deterministic URLs and recovery receipts. Port conflicts are explicit. Cross-platform claims remain bounded by real evidence.
