# WikiDict six-language slice seal

Status: implemented M7 projection contract
Implementation: `hapa_language/wikidict_slices.py`
Tests: `tests/test_wikidict_slices.py`

## Outcome

The slice layer seals Italian, English, Japanese, Chinese, Vietnamese, and
Korean as logical views over one lossless legacy import. It does not import a
second corpus, copy an endpoint into each language, or create inferred lexical
objects. One SQLite read transaction fully re-derives the current namespace QA
facts and emits a deterministic shared manifest, six logical language
manifests, an exact 30-direction topology, and bounded offline replay fixtures.

The public entry points are:

- `registry_from_catalog(catalog)` — translate the pinned source catalog into
  the language-agnostic slice registry;
- `validate_slice_registry(registry)` — validate any N-language registry
  without a six-language schema constant;
- `WikidictSliceProjector(corpus, registry).seal(import_run_id, qa_run_id,
  acquisition_receipt)` — close one exact import, its current QA receipt, and
  the exact verified acquisition snapshot;
- `seal_wikidict_language_slices(...)` — closed pinned-catalog convenience
  entry point.

The projector returns canonical JSON data. Persistence and backup packaging
remain caller-owned; full QA may use transaction-local temporary staging, but
the projection never writes a persistent corpus table or duplicates a
`source_rows` record.

## Physical ownership

Ownership follows the source's actual storage, not a synthetic per-language
copy:

- a directed pair file is owned by its **target language** repository;
- a wordlist shard is owned by its **source language**;
- a language slice references pair files owned by other target languages when
  it is the source endpoint;
- every physical data file has exactly one owner.

The pinned catalog therefore closes 27 physical data blobs: 20 pair TSV files
and seven wordlist blobs. English has two wordlist shards; “six wordlists” is a
logical count and must never be reported as six physical files. The complete
import inventory also retains ten logical LICENSE/README evidence files, for
37 logical inventory paths. The real import acceptance oracles are:

| Logical owner | Owned pair files | Owned wordlist blobs | Physical rows |
| --- | ---: | ---: | ---: |
| English (`en`) | 5 | 2 | 8,784,746 |
| Italian (`it`) | 5 | 1 | 3,333,907 |
| Japanese (`ja`) | 5 | 1 | 2,545,270 |
| Chinese (`zh`) | 5 | 1 | 2,529,794 |
| Vietnamese (`vi`) | 0 | 1 | 1,242,296 |
| Korean (`ko`) | 0 | 1 | 446,215 |
| **Shared closure** | **20** | **7** | **18,882,228** |

These row counts are acceptance evidence, not schema constants. The projector
derives and cross-checks them from `source_rows`, each immutable file receipt,
the terminal import receipt, and the current QA receipt. The pinned catalog
translator also installs the independently reviewed executable oracle: 27 data
files, 579,179,529 bytes, 18,882,228 rows, 20 pair files / 7,602,720 rows,
seven wordlist files / 11,279,508 rows, 44 duplicate extras, zero pair-source
conflict rows, 480 maximum payload bytes, and zero unterminated rows. Each
source file is streamed in line order before these external totals are
compared. The seal verifies contiguous line numbers and byte offsets, every raw
row/source/target SHA-256, exact pair TAB framing, LF placement, reconstructed
artifact SHA-256, and reconstructed Git `blob <length>\0<bytes>` SHA-1. A
coherently self-consistent parser receipt that skipped, reordered, or replaced
equal-length bytes therefore cannot seal. A future catalog supplies a new
registry oracle; no algorithm or schema change is needed.

## Direction topology and resource debt

Six languages produce 30 ordered directions. The pinned historical catalog
contains 20 directions and lacks ten because no pinned Vietnamese- or
Korean-target repository exists. The unordered topology is:

- six reciprocal pairs among English, Italian, Japanese, and Chinese;
- eight one-way pairs from Vietnamese or Korean into those four targets;
- one absent Vietnamese–Korean pair;
- 14 of 15 unordered pairs have at least one physical direction.

An available direction is emitted as
`available_legacy_title_alignment`. An unavailable direction is emitted as
`resource_debt` with the typed code `target_repository_unavailable`. It has no
artifact ID, no row count, and no discovery eligibility. Its truth boundary is
`missing_artifact_is_not_lexical_absence`. Neither state asserts lexical
equivalence or lexical absence.

The generic registry also supports
`artifact_unavailable_in_pinned_tree`. This is the typed debt state for a
single absent pair file when the target repository itself exists—for example,
an added language whose historical tree is only partially populated. It is
distinct from `target_repository_unavailable`, remains `resource_debt`, and
keeps the same no-absence truth boundary.

## Exact QA summary

Every physical data-file record contains independent dimensions rather than a
single lossy “clean” count:

- physical, observation, duplicate, and conflict rows;
- parser anomaly and parser semantic-quarantine rows;
- namespace fact count and distinct namespace-quarantined rows;
- known non-main and unknown-colon rows;
- unknown-namespace rows;
- anomaly facts, distinct rows, and exact marker occurrences;
- reciprocal disagreement memberships and distinct member rows;
- the distinct union of all QA-quarantined rows;
- explicit zeroes for numeric namespace-zero classification, discovery, gap
  jobs, and Card jobs.

The per-file values are summed and checked against the independently rederived
current QA receipt. Reciprocal disagreement *facts* remain a global count;
per-file and per-slice values are named memberships because one disagreement
can touch two physical files. Overlapping quarantine reasons are not summed as
if they were disjoint.

## Stable content versus custody

The returned receipt separates two identities:

1. `stable_content_sha256` binds source snapshot/import content identity,
   parser and QA policy identity, exact file content and row digests, physical
   ownership, the external physical oracle, QA summaries, topology, logical
   slices, and offline fixtures. It also binds independently verified snapshot
   repository and inventory digests. It excludes the acquisition receipt SHA
   because acquisition timestamps change during an otherwise identical fresh
   acquisition.
2. `custody_receipt_sha256` binds the stable content digest to the exact
   terminal import receipt, acquisition job and receipt SHA, and QA receipt
   SHA. Its `started_at` and `acquired_at` values are exact summaries whose
   named authority remains the verified acquisition receipt.

The supplied acquisition receipt is mandatory. Its own digest must match the
immutable import authority, and its snapshot must exactly match every registry
repository commit **and tree OID**, every data/LICENSE/README path, and every
Git blob OID. A registry with a fabricated tree cannot seal even when all
individual blob pins happen to match.

Two isolated acquisitions of identical source content must reproduce the
stable content, topology, and fixture digests while producing distinct custody
digests. This is intentional: sameness of content is not sameness of custody.

## Offline fixtures

The shared manifest contains deterministic, network-free fixtures:

- one exact source-byte wordlist witness per language;
- one byte-prefix witness per language, replayed by exact file-import and line
  locator with no trim, normalization, folding, or transliteration;
- one result for every ordered direction: an exact pair-row witness when the
  artifact exists, or the typed resource-debt result when it does not.

Fixtures expose UTF-8 bytes as lowercase hex plus exact source pointers and
digests. They are custody and replay smoke evidence, not a claim that the
chosen title is a lexical sense or teachable expression. A future searchable
adapter may add rebuildable lookup indexes, but it must not replace these
source-byte identities.

## Truth boundary

The slice seal explicitly records:

- title alignment is not lexical equivalence;
- missing artifact is not lexical absence;
- no legacy row is accepted for teaching;
- no legacy row is eligible for opportunity discovery, a gap job, or a Card
  job after this projection;
- script, script variant, regional variety, lemma, morphology, tokenization,
  and lexical sense are not inferred;
- exact source bytes require no language adapter.

Opportunity discovery must add separately pinned lexical-sense and usage/corpus
evidence after namespace closure. It may reference this seal as historical seed
custody, but it cannot promote the seed rows themselves.

## Verification

Focused deterministic verification:

```sh
PYTHONPYCACHEPREFIX=/private/tmp/hapa-language-pycache \
  python3 -m unittest tests.test_wikidict_slices
```

The fixtures prove the 27-file ownership closure, 30-direction topology,
per-file/global QA reconciliation, raw-row byte reconstruction, zero source-row
writes, exact and prefix replay, partially populated expansion to a seventh
language, idempotent resealing, and content-versus-custody behavior across
fresh isolated acquisitions. Adversarial branches reject a changed blob pin,
changed tree OID, changed byte oracle, coherently changed row oracle,
equal-length raw substitution, and ordered-offset tampering. Fixture row counts
prove mechanics only; the executable real oracle and table above remain the
full-corpus acceptance gate.
