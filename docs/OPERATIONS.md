# Operations guide

Status: current bounded operations entry point  
Reviewed: 2026-07-15

Use an isolated `HAPA_LANGUAGE_STATE_ROOT`, run `doctor`, `init`, `launch`, `server status`, and `smoke`, and stop the exact managed instance before maintenance. The installed console command is `hapa-language`; a source checkout may use `python3 -m hapa_language`. Managed desktop lifecycle evidence is macOS-scoped.

`launch` opens a clean loopback URL, and the first-party page establishes its bounded local session automatically. Operators do not retrieve or paste a browser code; lifecycle output contains only non-secret readiness facts.

Back up both ledgers, verify before relying on a backup, and rehearse offline replacement separately from live verification. Peer snapshots are operator-provided local bytes; there is no remote ingestion. Hypercore is optional and requires compatible Node dependencies installed from the pinned sidecar lockfile. Runtime health, transfer completeness, and public acknowledgement are different facts.

Release from a clean wheel, traverse installed docs/assets, run the full test suite, record skips, and verify rollback against durable state. See [packaging and lifecycle](PACKAGING_AND_LIFECYCLE.md), [backup and recovery](BACKUP_RECOVERY.md), [offline recovery](OFFLINE_RECOVERY.md), [testing](TESTING.md), [security](SECURITY.md), and [limitations](LIMITATIONS.md).
