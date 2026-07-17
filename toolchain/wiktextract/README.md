# Wiktextract checkout-custody lock

This directory retains the exact macOS arm64/Python 3.12 toolchain used for
the six-edition parser acceptance boundary. It is a reproducibility artifact,
not application package data and not a production Wiktionary corpus.

`manifest.json` closes every retained byte. `sources/` holds the two pinned
projects and Wikitextprocessor's exact Scribunto gitlink target. `patches/`
adds a locked clock, explicit offline mode, the pinned Wikitextprocessor
dependency, forces Python's in-process BZip2 reader, provides inline
single-controller phase-two and thesaurus paths for `--num-processes 1`, and
removes the English extractor's implicit NLTK download. The exact public-domain
NLTK `words.zip` artifact and its `en` fileid provide the vocabulary.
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

Before constructing a command, the harness validates the externally pinned
manifest digest from the self-digest-checked source lock and recursively scans
every checkout descendant with `lstat` and no-follow descriptors. Regular
files and real directories are the only accepted node types; file, directory,
and broken symlinks, FIFOs, sockets, devices, missing/extra paths, and modified
bytes all fail closed. The same full verification runs again after extraction.

The harness accepts only the one path/length/SHA-256/manifest-role binding for
each of the six retained derived page fixtures. The Italian override and tiny
English full-dump fixture have separate exact bindings; a different edition,
copied file with the same basename, or other retained fixture role is not
eligible. The NLTK root is likewise bound to the exact `runtime_data`
`corpora/words.zip` row. An unzipped `corpora/words` directory cannot outrank
the governed ZIP: any such extra node, including a directory symlink, invalidates
the checkout before the extractor starts. `--home`, `--tmp`, and the common
parent of `--db-path`, `--out`, `--errors`, and `--receipt` must be three
distinct, canonical, empty directories. The harness builds the exact
`python -m wiktextract.wiktwords --page ...` command, replaces the environment
with the locked allowlist and retained-venv-only `PATH`, and sets CPU, per-file,
and descriptor limits. The `--page` path executes in the controller rather
than the worker pool. A governed `--full-dump` mode accepts only the tiny
synthetic English `.xml.bz2` fixture; the exact sandbox denies process forks,
while phase two and thesaurus parsing remain in the one controller.

macOS does not enforce `RLIMIT_AS`. The outer supervisor instead uses native
`proc_listchildpids` and `proc_pidinfo` calls every 50 ms to sum the RSS of the
entire process tree. Fixture runs have a 1 GiB tree-RSS limit, 64 MiB aggregate
output limit, and 300-second wall deadline. The extractor runs in a new process
group; a breach freezes and terminates the group plus every recursively
observed descendant. Failed runs remove partial output and retain only a typed,
owner-private v2 receipt binding the exact fixture path, role, length, digest,
optional override, and pre/post no-follow inventory policy. Two clean
six-edition runs with this guard reproduce the raw and error goldens, including
byte-identical non-English output. Two clean full-path runs
also produced byte-identical output with a peak process count of one.
Adversarial tests prove recursive-child RSS, output, and deadline breaches,
unsafe output-tree rejection, and twenty immediate-success runs that close the
native observer's short-process exit race. A separate retained 100-run stress
receipt records the same immediate-exit path without adding that cost to every
ordinary test-suite run.

The English vocabulary probe closes the exact 377,223-word effective set and
its classification deltas. It retains stable cases, newly recognized words,
and reviewed changes such as `children`, `bandwidth`, and `backpack` moving
from `english` to `romanization`. Missing, modified, extra, or symlinked NLTK
runtime data fails before extraction; automatic download remains absent and
the sandbox independently denies network access.

Every successful raw output must then pass
`canonicalize_wiktextract_jsonl`, which enforces the 64 MiB input cap and the
entry-language postcondition without flattening edition-specific schemas.

The real API responses are licensed revision fixtures with permanent/history
attribution. The derived excerpts disclose their modifications and exercise
an empty template database; they do not prove production dump equivalence.

## Truth boundary

Fixture acceptance is verified. Production execution remains blocked because:

- a complete same-XML dependency fixed point for templates, modules, Data,
  MediaWiki messages, localized namespaces, documentation, and testcases has
  not been acquired or proven;
- each edition's exact dated `namespacesv2` siteinfo companion is not acquired;
- an exact Commons sound-file redirect map is not acquired or explicitly excluded;
- production-scale extraction and its memory envelope have not been proven;
- streaming, sharded, checkpointed production canonicalization is not proven.

Offline interwiki absence is a typed warning requiring the siteinfo companion;
an uncached offline Wikidata dependency raises `OfflineDependencyError` instead
of silently returning fabricated empty evidence. The pinned extractor performs
no Commons network lookup: it synthesizes URL strings locally and can only read
sound redirects from an explicitly supplied local JSON file. The retained
fixtures contain no audio records, so that optional map is inapplicable to this
fixture proof; production remains blocked until an exact Commons redirect map
is acquired and bound, or governed production explicitly excludes that output.

No production corpus byte, application state, board, or backup is mutated by
this lock.
