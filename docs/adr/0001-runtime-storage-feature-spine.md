# ADR 0001 — Runtime, storage, and feature spine

Status: accepted  
Date: 2026-07-14

## Context

The prototype needs a dependable local service, UI/API/CLI parity, replayable history, simple installation, and no unnecessary infrastructure. The workstation's baseline `python3` is 3.9, while Node is available for the required Hypercore boundary.

## Decision

Use Python 3.9+ standard library, SQLite WAL projections, and a static same-origin client. Put all mutations in one application core used by UI, API, and JSON CLI. Keep mutable state under `~/.hapa-language`. Use explicit numbered migrations and rebuild projections from ordered events. SQLite is authoritative for private/local history; acknowledged shared history is authoritative in its origin Hypercore feed, with SQLite as outbox mirror and projection.

## Consequences

The app installs with few Python dependencies and remains inspectable. Async scale and rich ORM features are traded for a small audited loopback service. New surfaces must call the core rather than duplicate behavior.
