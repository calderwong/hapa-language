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

The only executable boundary is the release-bound application-package
launcher:

```sh
python -m hapa_language.wiktextract_launcher \
  --toolchain-root /absolute/path/to/toolchain/wiktextract \
  --workspace /absolute/absent/private-workspace \
  --edition en
```

Add `--full-dump` only for the governed tiny English fixture. Italian page
execution automatically selects the one exact retained override. Callers do
not supply a Python executable, fixture, override, vocabulary, output, or
receipt path. Direct `harness/run_fixture.py` execution exits before supervisor
import. The launcher invokes the extractor beneath this sandbox profile:

```text
/usr/bin/sandbox-exec -p '(version 1)(allow default)(deny network*)(deny process-fork)'
```

The launcher never imports checkout-owned harness or supervisor code. The
dedicated current custody packet
`release/wiktextract-boundary-manifest.json` binds the application-package
launcher, fixture boundary, and supervisor. The dated Prototype
`release/manifest.json` packet is historical evidence only and is not an
executable-custody authority. Before the package boundary can supervise an extractor, the
launcher validates the externally pinned
manifest digest from the self-digest-checked source lock and recursively scans
every checkout descendant with `lstat` and no-follow descriptors. Regular
files and real directories are the only accepted node types; file, directory,
and broken symlinks, FIFOs, sockets, devices, missing/extra paths, and modified
bytes all fail closed. The same full verification runs again after extraction.
Only then does the launcher descriptor-copy the inert retained harness
references, fixture, optional override, `words.zip`, runtime archive, lock, and
29 wheels into a fresh mode-0700 stage. Every copied file is mode 0600 and
single-link. Importing, reloading, resetting globals in, or directly calling a
retained reference always fails closed. The trusted launcher constructs the
closed child request, local bootstrap literal, and direct `subprocess.run`
boundary in its success path; there is no package application-executor
callback whose return can become a receipt. The trusted package fixture
boundary therefore runs in a fresh isolated interpreter, and replacing exposed
application functions in the parent process does not supply an execution
result. The child independently repeats the full pinned checkout verification
before calling the trusted package supervisor. This guarantee assumes the
release-bound launcher process, its interpreter and standard library, and the
operating-system process boundary remain intact. It does not claim resistance
to arbitrary code execution inside that trusted launcher process.

The launcher safely reconstructs the retained CPython runtime and fixed
site-packages tree without pip or caller-Python authority. Wheel `.data`
layouts, unexpected node types, file collisions, unproved native tags, and
native payloads without an arm64 Mach-O slice fail with
`sealed_runtime_environment_not_proven`. A staged `python -S` attestation binds
`sys.executable`, `sys.prefix`, `sys.base_prefix`, exact `sys.path`, the sole
site-packages root, all 29 distributions, and the 4,798-file environment
inventory. The exact expected sealed-environment object is required before and
after execution.

The harness accepts only the one path/length/SHA-256/manifest-role binding for
each of the six retained derived page fixtures. The Italian override and tiny
English full-dump fixture have separate exact bindings; a different edition,
copied file with the same basename, or other retained fixture role is not
eligible. The NLTK root is likewise bound to the exact `runtime_data`
`corpora/words.zip` row. An unzipped `corpora/words` directory cannot outrank
the governed ZIP: any such extra node, including a directory symlink, invalidates
the checkout before the extractor starts. The launcher creates distinct,
canonical, empty home, temporary, working, and output directories. The trusted
package fixture boundary builds the exact
`python -m wiktextract.wiktwords --page ...` command, replaces the environment
with the locked allowlist, staged-runtime-only `PATH`, staged-site-packages-only
`PYTHONPATH`, and `-S`, and sets CPU, per-file, and descriptor limits. The
`--page` path executes in the controller rather
than the worker pool. A governed `--full-dump` mode accepts only the tiny
synthetic English `.xml.bz2` fixture; the exact sandbox denies process forks,
while phase two and thesaurus parsing remain in the one controller.

macOS does not enforce `RLIMIT_AS`. The outer supervisor instead uses native
`proc_listchildpids` and `proc_pidinfo` calls every 50 ms to sum the RSS of the
entire process tree. Fixture runs have a 1 GiB tree-RSS limit, 64 MiB aggregate
output limit, and 300-second wall deadline. The extractor runs in a new process
group; a breach freezes and terminates the group plus every recursively
observed descendant. Failed runs remove partial output and publish no receipt.
Postflight hashes every staged file through an `O_NOFOLLOW` descriptor,
compares descriptor facts before and after to the recorded device, inode, mode,
link count, and size, and then rechecks path identity. Before publication, the
parent opens the output directory and all four claimed outputs with no-follow
descriptors, requires a closed filename inventory, single-link mode-0600
regular files, and exact role/name/length/SHA-256 authority, then rechecks each
descriptor and pathname across descriptor-relative intention/commit
publication. The complete owner-private v3 supervision receipt is validated
before publication. The launcher then directly creates three final mode-0600
control names with exclusive no-follow opens: `receipt.intent.json`,
`receipt.json`, and `receipt.commit.json`. Each file is fsynced, its directory
transition is fsynced, and its exact identity and bytes are reverified. The
intent binds the receipt and output authority while remaining explicitly
non-actionable. The commit binds the directory, intent, receipt, and exact
device/inode/mode/link-count/length/SHA-256 facts for every output. Two full
commit verifications across a final directory fsync are required before
success.

The publication path has no unlink, rename, replace, or temporary-name cleanup
operation. An occupied final name cannot be overwritten. A partial write,
failed fsync, replacement, extra file, or final verification failure is typed
and leaves all transaction and unrelated bytes in place. Exact recovery first
verifies a complete commit, fsyncs the directory, then verifies the same
commit again; a missing or altered intention, receipt, commit, directory, or
output remains non-actionable.
One fresh package-bound six-edition pass reproduced the raw and error goldens,
including byte-identical non-English output from the two earlier clean
acceptance passes. One fresh package-bound full-path run likewise reproduced
the earlier byte-identical output with a peak process count of one.
Adversarial tests prove recursive-child RSS, output, and deadline breaches,
unsafe output-tree rejection, and twenty immediate-success runs that close the
native observer's short-process exit race. A separate retained 100-run stress
receipt records the same immediate-exit path without adding that cost to every
ordinary test-suite run.

After execution, the launcher rechecks every descriptor-staged byte, the
runtime executable, and the complete no-follow runtime/environment inventory.
It removes inert harness references, wheels, runtime, inputs, home, temporary,
and working directories before starting the publication transaction. Cleanup
failure never creates an intention. Once intention publication starts, later
failure preserves the dedicated workspace for explicit recovery. Receipt v3 requires exact runtime,
launcher, package fixture boundary, package supervisor, sandbox, environment,
command, limits, and golden output identities; a syntactically shaped digest
is not accepted as evidence.

The launcher is a POSIX/macOS-arm64 release boundary: no-follow directory
descriptors, descriptor-relative exclusive final-name creation, and directory fsync
must be available. The caller supplies an absent canonical workspace beneath
an existing parent. That workspace is dedicated to this run, is removed with
generated partial outputs on prepublication failure, and is retained after
publication begins if recovery may be required. Windows and
shared/concurrently owned workspaces are outside this fixture profile.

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
