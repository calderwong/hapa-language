# Offline Wiktextract source overlay

Optional source-only overlay. It does not change the app's default parser or
acquisition path. Original notices and exact upstream revisions are retained.

Verify the archive hashes in source-lock.json before extracting. Place the
pinned Scribunto source and its COPYING under src/wikitextprocessor/lua/
mediawiki-extensions-Scribunto. Apply the corresponding patch from each
project root with git apply.

Use the pinned macOS arm64 Python 3.12 interpreter in a disposable venv.
Use the checked-in `toolchain/wiktextract-source/build-requirements.lock`
when installing build dependencies with `pip --no-index --require-hashes`
from a local wheel directory. The `locks/build-requirements.lock` entry in
`source-lock.json` is the path in the retained native evidence tree, not
the path in this overlay. Verify the checked-in lock against that entry’s
byte count and SHA-256 before use. Deny network access, set TZ=UTC,
LC_ALL=C.UTF-8, PYTHONHASHSEED=0 and SOURCE_DATE_EPOCH=1782864000, then use
pip wheel --no-build-isolation --no-deps --no-cache-dir once per source root.
Compare verifiedWheelSha256 in source-lock.json.

On Dec 13, 2026, both wheels were rebuilt byte-for-byte. This is not a claim
about runtime fixture replay or production Wiktionary extraction. No archives,
wheels, executable, corpus or test fixtures are distributed in this overlay.

## Accept one isolated fixture

The original Nexus supervisor and receipt validator measure execution and
output custody; a zero exit status does not prove extraction succeeded.
After an isolated single-entry run, pass its raw JSONL and diagnostic JSON
to `verify-fixture.py` with the independently pinned expected output digest
and entry identity. For the Dec 13 English witness:

```sh
python3 toolchain/wiktextract-source/verify-fixture.py en.jsonl errors.json \
  --word water --language en --pos noun \
  --expected-sha256 16cccf61427e7560a85427b3451c34c50ae42b7ae13dedbc79ea201d31d8a39a
```

Acceptance requires an empty parser `errors` array, exactly one entry with
the intended word/language/POS, and byte-for-byte equality to the pinned
digest. The isolated witness succeeds with the retained English vocabulary
archive; without it, the raw extractor exited zero but emitted a page error
and no entries. This command checks fixture outputs only. It does not run
or change the native supervisor, authorize a refresh, or certify corpus
coverage.

For an invocation with a separately retained ID, also pass
`--receipt receipt.json --expected-invocation <id>`. The receipt is a
closed JSON object: `schema` is `hapa.wiktextract.fixture-receipt.v1`,
`invocation` is the invocation ID, and `output_sha256` and
`diagnostics_sha256` identify the exact checked bytes. Supply the expected
ID from the producer's invocation record, not from the receipt being checked.
This checks consistency, not authenticity or freshness on its own.
It is a portable verifier slice inspired by native a87881d; it does not
replace the native supervisor's process, custody or publication controls.
