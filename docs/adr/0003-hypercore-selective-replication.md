# ADR 0003 — Hypercore selective replication

Status: accepted  
Date: 2026-07-14

## Context

The requirements retain Hypercore as the feed direction, demand sparse/selective transfer, and reject last-write-wins knowledge. Local Hapa implementations already prove Python-to-Node JSON boundaries, selective Hypercore downloads, signed receipts, and two-process recovery. No local Autobase implementation was found.

## Decision

Pin an app-local sidecar to `hypercore@11.33.2` and `hyperswarm@4.17.0`. Use one small catalog core, one origin-owned core per selectively shareable Card bundle, and optional media cores. SQLite remains the replayable local projection. Use event identifiers for idempotent append/recovery. Keep competing contributor and curator feeds; reference rather than overwrite.

Defer Hyperbee and Autobase. A JSON bundle export is never labeled Hypercore sync. When the sidecar or dependencies are absent, report an unavailable adapter and keep local work operational.

## Consequences

The prototype demonstrates a real, narrow feed boundary without turning distributed ordering into cultural consensus. App-local Node dependencies increase package size and require explicit lifecycle/doctor checks.
