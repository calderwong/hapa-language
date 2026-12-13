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
