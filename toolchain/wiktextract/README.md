# Wiktextract checkout-custody lock

This directory retains the exact macOS arm64/Python 3.12 toolchain used for
the six-edition parser acceptance boundary. It is a reproducibility artifact,
not application package data and not a production Wiktionary corpus.

`manifest.json` closes every retained byte. `sources/` holds the two pinned
projects and Wikitextprocessor's exact Scribunto gitlink target. `patches/`
adds a locked clock, explicit offline mode, the pinned Wikitextprocessor
dependency, and removes the English extractor's implicit NLTK download.
`wheelhouse/` and `locks/` support a clean `pip --no-index --require-hashes`
install. `licenses/` retains notices independently of wheel installation.

## Deterministic build overlay

1. Extract the three archives into separate fresh directories.
2. Place Scribunto commit `d35ca1f8d5fd23f1a9915e497cc00cac238f28c4`
   beneath Wikitextprocessor at
   `src/wikitextprocessor/lua/mediawiki-extensions-Scribunto`.
3. Apply `patches/wikitextprocessor-offline-clock.patch` and
   `patches/wiktextract-pinned-offline.patch` with `patch -p1` from their
   respective roots.
4. Build each project twice with the retained Python runtime, the build lock,
   `SOURCE_DATE_EPOCH=1782864000`, `PYTHONHASHSEED=0`, `TZ=UTC`, `LC_ALL=C.UTF-8`,
   package indexes disabled, and macOS sandbox network denial.
5. Require the two builds to be byte-identical and match the wheel hashes in
   `receipts/acceptance.json` before replacing anything in `wheelhouse/`.

The exact source archives, patches, wheels, transitive locks, publisher
receipts, runtime identity, and repeated-build receipts are all covered by the
closed inventory.

## Fixture execution

Run `harness/run_fixture.py` with the retained venv interpreter. The harness
verifies that it is itself running under the exact retained executable and
launches the extractor beneath this sandbox profile internally:

```text
/usr/bin/sandbox-exec -p '(version 1)(allow default)(deny network*)(deny process-fork)'
```

The harness accepts only retained, canonical, non-symlinked checkout fixtures
for `en`, `it`, `ja`, `zh`, `vi`, or `ko`. `--home`, `--tmp`, and the common
parent of `--db-path`, `--out`, `--errors`, and `--receipt` must be three
distinct, canonical, empty directories. It builds the exact
`python -m wiktextract.wiktwords --page ...` command, replaces the environment
with the locked allowlist, and sets CPU, per-file, and descriptor limits. The
`--page` path executes in the controller rather than the worker pool.

macOS does not enforce `RLIMIT_AS`. The outer supervisor instead uses native
`proc_listchildpids` and `proc_pidinfo` calls every 50 ms to sum the RSS of the
entire process tree. Fixture runs have a 1 GiB tree-RSS limit, 64 MiB aggregate
output limit, and 300-second wall deadline. The extractor runs in a new process
group; a breach freezes and terminates the group plus every recursively
observed descendant. Failed runs remove partial output and retain only a typed,
owner-private receipt. The six retained successful receipts reproduce the raw
golden hashes; the largest observed tree peak was 212,434,944 bytes. Adversarial
tests prove recursive-child RSS, output, and deadline breaches plus unsafe
output-tree rejection.

Every successful raw output must then pass
`canonicalize_wiktextract_jsonl`, which enforces the 64 MiB input cap and the
entry-language postcondition without flattening edition-specific schemas.

The real API responses are licensed revision fixtures with permanent/history
attribution. The derived excerpts disclose their modifications and exercise
an empty template database; they do not prove production dump equivalence.

## Truth boundary

Fixture acceptance is verified. Production execution remains blocked because:

- a real dated dump's required template/module closure has not been acquired;
- production-scale extraction and its memory envelope have not been proven;
- the retained NLTK Brown corpus is publisher-marked non-commercial, requiring
  an authentic Human release decision before commercial or unrestricted use.

No production corpus byte, application state, board, or backup is mutated by
this lock.
