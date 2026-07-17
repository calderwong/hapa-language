# Exact core-six Wiktionary acquisition

Status: implemented custody mechanics; production bytes not acquired  
Reviewed: 2026-07-16  
Board Card: `hlang-wiktionary-core-six-acquire`

Hapa Language has one production Wiktionary byte-acquisition boundary for the
English, Italian, Japanese, Chinese, Vietnamese, and Korean editions. It is a
restart-safe local custody mechanism, not an extractor, lexical database,
coverage result, or teaching source.

## Closed source authority

Production members come only from
`data/source-locks/wiktionary-core-six-20260701.json`. The lock contains six
dated `20260701` `pages-articles.xml.bz2` URLs, exact byte lengths, and
publisher SHA-1 values. Its verified closure is 6 members and 2,161,677,694
compressed bytes. Runtime callers cannot provide or override a URL, mirror,
`latest` alias, redirect, filename, checksum, language, or destination path.

Network access is denied by default. The sole accepted authority token is
`allow_exact_locked_wikimedia_https`, and it applies only to an `acquire` job.
The transport refuses redirects, requires the final URL to equal the lock,
uses identity encoding, validates `Content-Length`, and requires an exact
`206 Content-Range` when resuming.

## Local custody flow

Each member moves through this bounded sequence:

1. Replay the existing partial through SHA-1 and SHA-256 before resuming.
2. Read no more than the worker byte budget and never more than 8 MiB in one
   transport read; the production default is 1 MiB reads and a 64 MiB worker
   step.
3. Fsync the partial and store a content-addressed partial receipt.
4. At exact length, reject trailing bytes and compare the publisher SHA-1.
5. Move verified bytes into the owner-only local SHA-256 object store and
   write an immutable member receipt.
6. Quarantine permanent URL, range, encoding, size, or digest failures. Retain
   a partial only for a typed transient interruption.

The vault chooses every path beneath the application state root. Managed
directories and files must be real, owner-held paths; symbolic links and
multi-link files fail closed. Receipts and objects are not exported by status,
API, CLI, or browser projections.

No cohort receipt exists until all six exact members deep-verify in the same
source-lock closure. The six-of-six receipt is written atomically and remains:

- `queryable: false`;
- `extraction_eligible: false`;
- `backup_verified: false`;
- `promotion_allowed: false`; and
- not accepted for teaching or Card creation.

## Capacity permission

Every worker phase records a fresh, append-only observation with a five-minute
TTL. The receipt separates:

```text
volume_total_bytes
immediately_free_bytes
important_usage_available_bytes
estimated_reclaimable_bytes
build_peak_bytes
untouched_reserve_bytes
measured_at
expires_at
```

On macOS, valid important-usage capacity can authorize reclaimable space while
the immediately-free reading must still preserve the locked 64 GiB untouched
reserve. An unavailable or inconsistent optional reading falls back to the
conservative immediately-free gate. A capacity receipt authorizes an attempt;
it is not evidence that any byte was acquired, verified, extracted, backed up,
or promoted.

## Durable jobs and recovery

The job ledger accepts only `plan`, `acquire`, and `verify`. Stored commands
require an idempotency key. New jobs require expected state `absent` and
version `0`; `cancel`, `resume`, and `recover` require the exact last-read state
and version. Events are immutable files in a single sequence- and SHA-256-
verified hash chain. Raw idempotency keys, URLs, paths, headers, and exception
details are never returned.

A cross-process worker lock serializes phases. A claimed job receives a
renewable lease; expired work is recorded as `interrupted` before it can be
`recovered`. Every bounded acquisition step checkpoints its member index and
byte progress before releasing the lease as `partial`. Cancellation is
cooperative at that durable boundary. Service startup resumes only an existing
ledger and remains inert on a clean state root.

## Operator surfaces

- Browser: Data Foundation → Wiktionary core-six acquisition.
- API status: `GET /v1/data-foundation/wiktionary-acquisition`.
- API jobs: `GET|POST /v1/data-foundation/wiktionary-acquisition/jobs` and the
  job detail/action routes.
- CLI: `hapa-language data wiktionary status|jobs|show|plan|acquire|verify|cancel|resume|recover|worker`.

Reads require normal protected authority. Browser mutations additionally use
the automatic same-origin session, CSRF token, and idempotency header. An HTTP
submit only acknowledges the durable command; it does not own or wait for the
download.

## Rights and truth boundary

Wiktionary text requires attribution, contributor-history retention, and
ShareAlike handling. Non-text media is outside this lock. Export remains
conditional per record and cannot be inferred from dump custody alone.

An edition corpus is not an entry-language corpus. Source availability is not
lexical coverage; missing source material is not lexical absence; cross-edition
entries are not lexical equivalence. These bytes cannot support a gap,
opportunity, ranking, lesson, or Card claim until the separately locked offline
Wiktextract toolchain, current builder, linguistic evidence, review, backup,
and promotion gates all verify.

## Current readiness

The implementation, exact lock validation, fixture-scale bounded streaming,
resume, quarantine, atomic closure, ledger recovery, and operator contracts
are tested. Production readiness remains false because:

- the six real dump members have not been acquired or sealed;
- exact source-archive, Python runtime, and transitive wheel hashes for the
  offline Wiktextract environment are unavailable;
- exact commands and six-edition golden extraction outputs are unverified;
- no current Wiktionary builder or query provider has been proven;
- no production cohort backup has been independently verified.

No test in this slice contacts Wikimedia or represents fixture bytes as a real
download, extraction, lexical record, coverage fact, or runtime receipt.
