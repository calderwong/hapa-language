# Testing and verification

Status: current contributor runbook  
Reviewed: 2026-07-15

Use Python 3.9 or newer. Tests use isolated temporary state and synthetic fixtures; do not point them at a real learner state root.

```sh
python3 -m unittest discover -s tests
python3 -m hapa_language --state-root /tmp/hapa-language-smoke smoke
```

For documentation-only work:

```sh
python3 scripts/build_documentation_manifest.py
python3 -m unittest tests.test_documentation_suite tests.test_documentation_ui
```

For packaging or runtime-asset changes:

```sh
python3 -m unittest tests.test_packaging
```

For the dedicated multilingual corpus store:

```sh
python3 -W error::ResourceWarning -m unittest tests.test_corpus_store
```

This gate includes concurrent migration/hash/rollback checks, exact Unicode
byte identity, canonical opportunity truth validation, foreign/future and
unsafe path/inode refusal, owner-mode and descriptor handling, score/triage
compare-and-set regressions, snapshot-consistent deterministic rebuilds and
digests, capped integrity findings, required index plans, a 2,500-title
synthetic load, bounded query limits, and a byte-for-byte proof that
private/public ledger files do not change.

For exact-lock Wiktionary acquisition mechanics and UI/API/CLI parity:

```sh
python3 -m unittest \
  tests.test_wiktionary_acquisition \
  tests.test_wiktionary_acquisition_jobs
```

These tests use six tiny `fixture://` members and injected in-memory responses.
They exercise bounded reads, exact resume ranges, SHA-1/SHA-256 closure,
quarantine, atomic six-of-six sealing, append-only job recovery, security, and
closed browser models. They make no Wikimedia request and are not production
download, extraction, or runtime evidence.

Node-backed Hypercore tests require a compatible Node.js runtime and dependencies installed with the pinned `sidecar/package-lock.json`; absence must be reported as unavailable or a deliberate skip, never as a passing integration. Browser speech and live assistive-technology behavior require an explicit manual pass. Historical audit counts are dated evidence, not a current test inventory.

Before release, confirm source and installed-wheel traversal, exact package assets, broken local links, documented command parsing, schema validation, private-data canaries, loopback/auth boundaries, keyboard use, narrow layout, reduced motion, forced colors, rollback, backup, and recovery. Record exact commands, environment, results, skips, and residual limitations.
