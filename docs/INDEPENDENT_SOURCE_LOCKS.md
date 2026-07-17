# Independent lexical source and extractor locks

Status: metadata locked; production custody bytes not acquired; extraction not executable

Reviewed: 2026-07-17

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

The Wiktionary lock contains six dated edition relations and exactly 18 raw
custody members: six `dumpstatus.json` files, six dated SHA-1 manifests, and
six `pages-articles.xml.bz2` objects. English and Chinese bind the XML under
`articlesdumprecombine`; the other four editions bind it under `articlesdump`.
Raw metadata contributes 169,059 bytes and the XML objects contribute
2,161,677,694 bytes, for an exact 2,161,846,753-byte custody closure. Metadata
length/SHA-256 pins, publisher SHA-1 values, and six offline relation proofs
must all verify. Edition scope is explicit: an `itwiktionary` dump is an
edition corpus, not proof that every entry is Italian or that its parser
coverage equals another edition.

The dated six-member `siteinfo2-namespacesv2` set is recorded only as a
separate extraction-dependency recommendation. It is not part of the 18-member
source cohort and this lock does not authorize its acquisition.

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
| Complete compressed custody cohort | 2,161,846,753 | 79,226,214 |
| Extraction output | 68,719,476,736 | 2,147,483,648 |
| Normalized index | 51,539,607,552 | 4,294,967,296 |
| Rebuild workspace | 68,719,476,736 | 4,294,967,296 |
| Quarantine | 8,589,934,592 | 1,073,741,824 |
| Build peak | 137,438,953,472 | 12,884,901,888 |
| Backup destination minimum | 137,438,953,472 | 17,179,869,184 |

An independent backup is required. These caps do not prove that the present
machine, state volume, or backup destination passes the live start gate. The
implemented Wiktionary acquisition worker now combines its fresh observation
with the canonical device-scoped shared reservation and cooperative chunk
checks. The toolchain still has no production extraction worker, so it claims
no `wiktextract_extraction` lease. Such a worker remains blocked until it binds
the 137,438,953,472-byte production peak and 68,719,476,736-byte reserve to the
shared ledger, checks the lease from its process-tree supervisor and every
large output stage, and cleans partial output on a typed capacity failure.

The Wiktionary planning input includes all 169,059 raw metadata bytes as well
as the 2,161,677,694 XML bytes; the XML subtotal is not the acquisition total.

## Wiktextract toolchain boundary

The checkout-custody toolchain now retains and closes:

- Wiktextract `1.99.7` at commit
  `e62056b1f7954ce7b17730606bfa7707b63af3cd`;
- Wikitextprocessor `0.4.96` at commit
  `e7887d54f58ea8a33318dbecb8317bba5e62b933`;
- its required Scribunto gitlink at commit
  `d35ca1f8d5fd23f1a9915e497cc00cac238f28c4`;
- CPython `3.12.11` for macOS arm64, including publisher and executable
  identity;
- the exact 757,777-byte public-domain NLTK `words.zip` artifact and its `en`
  fileid, with automatic download disabled; and
- 31 exact wheels, two hash locks, 68 retained notices, build patches, runtime
  data, fixtures, goldens, and acceptance receipts.

Every retained byte is listed by path, role, length, and SHA-256 in
`toolchain/wiktextract/manifest.json`. Missing, extra, modified, or symlinked
artifacts fail closed. Builder, verifier, and execution preflight enumerate
every descendant through `lstat` and no-follow descriptors; directory/broken
symlinks and unexpected node types fail just like file symlinks. The two
patched project wheels were built twice under a
fixed epoch and network denial and were byte-identical. A clean separate venv
was installed with `--no-index`, `--only-binary`, and `--require-hashes` under
network denial; its socket negative control failed as expected and `pip check`
passed.

One licensed, revision-pinned real response and one disclosed adapted parser
fixture are retained for each of `en`, `it`, `ja`, `zh`, `vi`, and `ko`.
Execution first verifies the externally pinned manifest and then binds the
selected edition, optional Italian override, tiny English full dump, and NLTK
vocabulary to their exact canonical paths, lengths, SHA-256 digests, and
authorized manifest roles. A modified file, wrong edition, same-basename copy,
or competing unzipped/symlinked NLTK corpus fails before command construction.
The dedicated current custody packet
`release/wiktextract-boundary-manifest.json`, with its own SHA-256 sidecar,
binds the trusted application-package launcher, fixture boundary, and
supervisor. The dated Prototype packet at `release/manifest.json` is explicitly
historical evidence and has no executable-custody authority. The launcher
verifies the entire checkout before
execution, descriptor-copies inputs plus inert retained harness references into
a private stage, and reconstructs a fixed `python -S` runtime plus 29-wheel
site-packages tree without caller-Python or pip authority. No checkout-owned
Python is imported or executed. Importing, reloading, resetting globals in, or
directly calling either retained reference always fails closed. The launcher
constructs the closed request and local bootstrap and invokes the operating
system child directly; its success path has no replaceable application
executor callback. The package fixture boundary runs in a fresh isolated
interpreter, so replacing exposed application functions in the parent process
cannot provide an execution result. That child independently repeats the
pinned checkout verification before its package-owned supervisor can start.
This boundary assumes the trusted launcher process, interpreter, standard
library, and operating-system process mechanism remain intact; arbitrary code
execution inside the trusted launcher process is out of scope. Wheel `.data`
or unproved native layouts remain typed-ineligible.

The launcher binds executable/prefix/sys.path/site-packages, all 29
distributions, and the 4,798-file environment inventory. It requires the exact
sealed-environment object before and after execution. Staged-file postflight
opens each path with `O_NOFOLLOW`, hashes the already-open descriptor while
matching recorded device, inode, mode, link count, and size before and after,
then rechecks path identity. Before receipt publication, the parent opens the
mode-0700 output directory without following links, requires exactly the four
claimed filenames and no other nodes, and opens every claim with `O_NOFOLLOW`.
Each claim must be a single-link mode-0600 regular file whose descriptor hash,
before/after facts, final pathname identity, role, filename, byte length, and
SHA-256 equal the retained authority. Those descriptors remain open and are
rechecked across a three-file intention/commit transaction. The launcher
directly creates the final mode-0600 `receipt.intent.json`, `receipt.json`, and
`receipt.commit.json` names with exclusive no-follow opens; every file and
every directory transition is fsynced and reverified. The intent binds the
exact receipt bytes and output authority but is explicitly non-actionable. The
commit binds the directory, intent, receipt, and exact
device/inode/mode/link-count/length/hash facts for all four outputs. Success is
returned only after two complete commit verifications across a final directory
durability barrier.

The publication protocol never unlinks, renames, or replaces a control name.
An occupied name, write/fsync ambiguity, racing replacement, or later
verification failure therefore preserves all transaction and unrelated bytes
for inspection; it cannot delete a new occupant based on an earlier identity
check. A recovery entry point accepts only the exact complete commit, fsyncs
the directory, and reverifies it before returning actionable state. Failures
before publication remove the required-absent dedicated workspace and partial
outputs; once intention publication starts, failure preserves that workspace
for explicit recovery. The complete supervision receipt is internally
validated before any intention is created.
Supervision receipt v3 records exact fixture and optional override bindings,
runtime/environment/command hashes, fixed limits, golden outputs, and the
pre/post no-follow policy. A fresh package-bound pass of all six editions and
the tiny full-dump path reproduced every retained raw, error, stdout, and
stderr golden byte; it supersedes the older checkout-bound execution receipts.
Controller-only `--page` execution runs with a fixed clock and environment,
staged-runtime-only `PATH`, staged-site-packages-only `PYTHONPATH`, `-S`,
network and process forks denied, and
CPU/file/descriptor limits. The governed `--num-processes 1` overlay also keeps
full-dump phase two and English/Chinese thesaurus preprocessing inline. Offline
dump decompression always uses Python `bz2.open`, regardless of host tools. A
twice-run synthetic `.xml.bz2` fixture traverses phase one and phase two with a
peak process count of one. A macOS
`libproc` supervisor now recursively sums controller and descendant RSS every
50 ms, accounts all files beneath three dedicated empty output roots, and
enforces a 1 GiB tree-RSS cap, 64 MiB aggregate-output cap, and 300-second wall
deadline. Each run is isolated in a new process group; a breach terminates the
group and recursively observed descendants and removes partial output. All six
package-bound supervised runs stayed beneath the caps and match canonical
goldens; all non-English outputs stayed byte-identical to the two earlier clean
acceptance passes. The
canonicalizer hashes entry-language rejections; this is required because the
pinned Japanese extractor does not honor the requested capture language.
Edition-specific schema asymmetry is preserved rather than coerced.

The English differential closes the effective 377,223-word set, stable
classifications, gains, and reviewed changes such as `children`, `bandwidth`,
and `backpack` moving to `romanization`. Missing or modified vocabulary bytes
fail before extraction. No rights-review blocker remains for this dependency.

This closes **fixture execution only**. The committed lock records fixture
acceptance, but the live status projection sets `fixture_execution_eligible`
true only after the complete checkout inventory verifies at that request.
The generic and production execution fields remain false. A production dated
dump needs a complete same-XML dependency fixed point (including Template,
Module, Data, MediaWiki messages, localized namespaces, `/documentation`, and
`/testcases`), each exact dated `namespacesv2` siteinfo companion, an exact
local Commons sound-file redirect map or an explicit governed exclusion of
redirected audio URLs, backed-up source custody, streaming/sharded/checkpointed
canonicalization, and a bounded production-scale resource run. macOS rejects `RLIMIT_AS`, so an
address-space limit is still not claimed; the recursive RSS cap is enforced
for the retained fixtures only and is not extrapolated to a full dump. Offline
interwiki absence emits a typed warning requiring siteinfo; an uncached offline
Wikidata dependency raises `OfflineDependencyError`. These are typed blockers,
not missing implementation disguised as success. A source-level network-call
inventory finds no Wiktextract network client: Commons URLs are synthesized
locally, while the optional redirect map is read only from a caller-supplied
JSON file. The retained outputs have no audio records, so that map is explicitly
inapplicable to fixture acceptance rather than silently treated as complete.

## Read-only inspection

The CLI status command dispatches before application-state initialization:

```sh
hapa-language data source-locks status
```

It validates the committed manifests, evaluates Tatoeba expiry, performs a
read-only closed checkout verification, and returns a
`hapa.language.source-lock-status.v3` projection. It creates no state root,
uses no network, and exposes no acquire, relock, authority, extraction, or
promotion action. Missing or drifted checkout custody reports a typed failure
and forces fixture eligibility false even when the declarative lock is valid.

Authenticated local API clients can read the same bounded projection:

```text
GET /v1/data-foundation/source-locks
```

The independent source-lock surfaces explicitly report production
`source_bytes_acquired: false`,
`human_authority_claimed: false`, fixture versus production eligibility, and
the blocking debt codes. The response digest is deterministic for the same
manifests and evaluation instant.

The separate Wiktionary custody status is a receipt-presence projection, not a
deep verification shortcut. It reports member/relation/cohort receipt presence
and current lengths, while final acquisition closure and an explicit `verify`
worker each rehash and reparse the complete cohort and return hash-bound deep
evidence. The evidence is one all-or-nothing production bundle over the exact
lock ID/schema/digest, receipt schemas, `synthetic: false`, 18/6 counts, byte
totals, and matching production vault. Synthetic fixture locks and receipts use distinct IDs,
schemas, markers, storage roots, and are never accepted by production
surfaces.

## Next governed gates

This lock work permits implementation planning, review, and deterministic
validation only. It does not permit source acquisition. The next sequence is:

1. relock the mutable Tatoeba cohort if expired or drifted;
2. obtain authentic Human decisions for checksum policy and Mandarin scope;
3. obtain a fresh live capacity receipt for each phase;
4. acquire the production dump and exact dated `namespacesv2` companions to an
   isolated staging area, compute local SHA-256 values, and retain exact rights
   and transport receipts;
5. derive and prove the complete same-XML dependency fixed point without
   filtering required documentation or testcase pages;
6. verify a complete independent backup, streaming canonicalization, and
   bounded production-scale resource envelope before extraction or promotion;
   and
7. only then build source-specific normalized evidence planes.

No later stage may infer lexical absence, expression equivalence, frequency,
Card readiness, or teaching acceptance from these metadata locks alone.
