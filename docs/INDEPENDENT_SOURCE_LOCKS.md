# Independent lexical source and extractor locks

Status: metadata locked; source bytes not acquired; extraction not executable

This contract closes the first reproducible boundary for independent lexical
and usage evidence. It pins exact Wiktionary and Tatoeba transport members for
English, Italian, Japanese, Chinese/Mandarin, Vietnamese, and Korean, records
their distinct rights obligations, and pins the source revisions planned for
Wiktextract extraction. It does **not** claim that a corpus was downloaded,
backed up, parsed, indexed, made queryable, or accepted as linguistic or
teaching truth.

The three canonical machine resources are:

- `data/source-locks/wiktionary-core-six-20260701.json`;
- `data/source-locks/tatoeba-core-six-weekly-20260711.json`; and
- `data/source-locks/wiktextract-toolchain-lock.json`.

Each manifest carries a canonical SHA-256. Runtime validation also pins that
digest in code, closes the allowed fields and members, and rejects a modified
manifest even if its embedded digest is recomputed. Reading the bundle uses no
network and accepts neither symlinks nor missing or extra members.

## Exact source cohorts

The Wiktionary lock contains the six dated `20260701` Wikimedia
`pages-articles.xml.bz2` members. Their publisher SHA-1 values and completed
`articlesdump` jobs are recorded per edition. The exact compressed total is
2,161,677,694 bytes. Edition scope is explicit: an `itwiktionary` dump is an
edition corpus, not proof that every entry is Italian or that its parser
coverage equals another edition.

The Tatoeba lock is the observed weekly `2026-07-11` cohort. Its 33 members and
79,226,214 compressed bytes close:

| Role | Members |
| --- | ---: |
| Detailed sentence records | 6 |
| Base author and license lineage | 6 |
| Sentence tags | 6 |
| Unordered direct-pair link files | 15 |

Every Tatoeba row pins URL, expected content length, `Last-Modified`, and
`ETag`. Those transport validators are not represented as publisher
cryptographic checksums. The publisher exposes mutable weekly URLs and did not
publish a checksum for this lock, so `publisher_checksum_not_published`
remains typed debt requiring an explicit Human protocol decision before any
acquisition. An agent cannot waive it or substitute an `ETag`.

Tatoeba's `cmn` member is labeled Mandarin only, not all Chinese. Whether that
slice satisfies the product's `zh` scope is the separate
`hapa_zh_maps_to_cmn_mandarin_only` Human product decision. No Human authority
is recorded by these manifests or status surfaces.

## Mutable-cohort expiry and drift

The committed Tatoeba observation expires at `2026-07-18T06:00:00Z`. At or
after that instant the lock reports `expired_relock_required`. Before expiry,
an observation fails closed as `drifted_relock_required` if it contains a
duplicate, missing, or extra member, or if any locked URL, byte length,
`Last-Modified`, or `ETag` changes. There is no implicit renewal. A fresh
research pass must create a new cohort lock and preserve the old one as dated
evidence.

Even an unexpired and byte-for-byte matching transport observation reports
`locked_human_authority_required`; acquisition remains ineligible until the
checksum and Mandarin-scope decisions are authentically recorded through a
future governed protocol.

## Rights planes

The evidence families remain separate throughout custody, derivation, export,
backup, and takedown:

- Wiktionary text uses a share-alike plane. Attribution, contributor history,
  additional imported-text obligations, and applicable per-page exceptions
  must remain attached. Non-text media is excluded from this lock.
- Tatoeba uses a per-sentence attribution plane with a conservative
  `CC-BY-2.0-FR` default. Sentence ID, username, source URL, created/modified
  dates, exact license and modification state, and translation-link direction
  remain required. Audio and experimental user-review exports are excluded.
- The historical CC0 WikiDict alignment seed is a third plane. Its terms never
  relax Wiktionary or Tatoeba obligations.

Source availability, a title link, or a sparse translation pair is never
evidence that an expression is absent, rare, equivalent, or ready to teach.

## Capacity contract

The manifests contain planning caps, not live storage measurements. Every
future acquisition or build phase must first append a fresh, target-bound
`hapa.language.macos-capacity-receipt.v2` containing:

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

The receipt is usable for at most five minutes and must cover the phase peak
while preserving a 68,719,476,736-byte untouched reserve. The locked planning
caps are:

| Plane | Wiktionary bytes | Tatoeba bytes |
| --- | ---: | ---: |
| Compressed sources | 2,161,677,694 | 79,226,214 |
| Extraction output | 68,719,476,736 | 2,147,483,648 |
| Normalized index | 51,539,607,552 | 4,294,967,296 |
| Rebuild workspace | 68,719,476,736 | 4,294,967,296 |
| Quarantine | 8,589,934,592 | 1,073,741,824 |
| Build peak | 137,438,953,472 | 12,884,901,888 |
| Backup destination minimum | 137,438,953,472 | 17,179,869,184 |

An independent backup is required. These caps do not prove that the present
machine, state volume, or backup destination passes the live start gate.

## Wiktextract toolchain boundary

The extraction plan pins:

- Wiktextract `1.99.7` at commit
  `e62056b1f7954ce7b17730606bfa7707b63af3cd`;
- Wikitextprocessor at commit
  `e7887d54f58ea8a33318dbecb8317bba5e62b933`; and
- a separate Python `3.12` environment targeting macOS arm64.

Execution is intentionally blocked. The source-archive SHA-256 values, exact
Python runtime artifact hash, transitive wheel inventory and hashes, and final
wheel-lock digest are unavailable because those artifacts have not been
acquired. Their fields remain `null` or an empty wheel list with typed debt;
they are never filled with example or placeholder hashes.

Before execution, a later bounded implementation must retain and hash both
source archives, select and hash the exact Python runtime, materialize every
transitive wheel, generate a `--require-hashes` lock, and prove a clean offline
install with package indexes and network disabled. It must also retain pinned
help output, settle the exact one-input command, and produce repeatable golden
outputs for all six editions. Until then, the command template is absent,
source bytes remain unacquired, and `execution_eligible` is false.

## Read-only inspection

The CLI status command dispatches before application-state initialization:

```sh
hapa-language data source-locks status
```

It validates the committed manifests, evaluates Tatoeba expiry, and returns a
`hapa.language.source-lock-status.v1` projection. It creates no state root,
uses no network, and exposes no acquire, relock, authority, extraction, or
promotion action.

Authenticated local API clients can read the same bounded projection:

```text
GET /v1/data-foundation/source-locks
```

Both surfaces explicitly report `source_bytes_acquired: false`,
`human_authority_claimed: false`, and the blocking debt codes. The response
digest is deterministic for the same manifests and evaluation instant.

## Next governed gates

This lock work permits implementation planning, review, and deterministic
validation only. It does not permit source acquisition. The next sequence is:

1. relock the mutable Tatoeba cohort if expired or drifted;
2. obtain authentic Human decisions for checksum policy and Mandarin scope;
3. close the toolchain artifact, runtime, wheel, command, and golden-fixture
   debts without networked installation at execution time;
4. obtain a fresh live capacity receipt for each phase;
5. acquire to an isolated staging area, compute local SHA-256 values, and
   retain exact rights and transport receipts;
6. verify a complete independent backup before promotion; and
7. only then build source-specific normalized evidence planes.

No later stage may infer lexical absence, expression equivalence, frequency,
Card readiness, or teaching acceptance from these metadata locks alone.
