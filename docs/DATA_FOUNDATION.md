# Data Foundation and Opportunity Lab

Status: local software foundation implemented; linguistic evidence acquisition and human calibration remain explicit work  
Reviewed: 2026-07-17
Board milestone: M7–M9 on `hapa-app-hapa-language`

## What is available

Hapa Language has one implemented local-first software path for six initial languages: English
(`en`), Italian (`it`), Japanese (`ja`), Chinese (`zh`), Vietnamese (`vi`),
and Korean (`ko`). The path covers immutable source custody, lossless import,
namespace and anomaly quarantine, bounded corpus queries, 30 directed
comparison routes, inspectable candidate discovery, evidence-bound value
ranking, append-only private triage, and deterministic candidate-only Hapa Card
proposals.

The same service core powers:

- the **Data Foundation** and **Opportunity Lab** areas in the local web app;
- the authenticated loopback API under `/v1/data-foundation`, `/v1/lexicon`,
  `/v1/opportunities`, and `/v1/full-data-backup`; and
- the JSON-first `data` and `opportunities` CLI command groups.

The first-party loopback page creates its short-lived same-origin session
automatically. There is no bootstrap value, bearer token, or code for a person
to look up and paste into the browser. Browser mutations still require the
session's in-memory CSRF value; API and CLI automation retain explicit bearer
authority.

## Current data truth

The sealed historical WikiDict import is a real local corpus, not a fixture. It
contains 27 data blobs, 579,179,529 source bytes, and 18,882,228 physical rows.
The six owned language views contain:

| Language | Physical rows |
| --- | ---: |
| English | 8,784,746 |
| Italian | 3,333,907 |
| Japanese | 2,545,270 |
| Chinese | 2,529,794 |
| Vietnamese | 1,242,296 |
| Korean | 446,215 |

The legacy topology supplies 20 of the 30 directed pair resources. Vietnamese
and Korean do not have target repositories in the pinned legacy set, and the
Vietnamese–Korean pair is absent. Those ten unavailable directions are
`resource_gap`; they are never interpreted as lexical absence.

Legacy rows do not carry numeric MediaWiki namespaces. Consequently, the
source-derived QA plane preserves all rows but keeps discovery, gap, and Card
eligibility at zero. It separately records known non-main prefixes, unknown
prefixes/namespaces, exact `@@@u0026` anomaly bytes, and reciprocal
disagreements. The real corpus query state is `historical_qa_gated`: its exact
source-row custody is auditable, but the title/search plane is empty and real
lexicon searches return no rows. Query and search providers are implemented
and fixture-tested; no populated real legacy search index or lookup claim is
made. A dated six-wiki QID/namespace-aware refresh route is specified. Its
historical capacity audit recorded `capacity_blocked`, but that short-lived
observation is now expired and cannot represent current capacity. The v2 live
preflight appends a fresh expiring receipt before production work. No current
snapshot bytes or freshness claim have been fabricated.

The API, CLI, and browser also expose a separate fail-closed current-refresh
projection. `GET /v1/data-foundation/current-refresh` and `data current status`
read the latest existing capacity receipt without measuring again, show exact
24-record acquisition and byte progress, inventory staged snapshots, verify the
active/previous lineage pointer, and return acquisition/build/activation/
rollback reason codes. The read creates no directory or receipt, uses no
network, and exposes no acquisition or lifecycle mutation. Verified source
objects are deeply rehashed; staged databases retain the explicitly narrower
receipt/content-address/byte-size inventory claim until their dedicated deep
verification gate runs. A shallow staged inventory or active-pointer match
never claims production-current coverage or satisfies an integrity-dependent
build, activation, or rollback gate. The browser gives this projection its own
read-only refresh control, separate from the measuring Data Foundation status.

The same status response embeds the pure hybrid-storage projection, also
available as `GET /v1/data-foundation/hybrid-projection` and
`data hybrid status`. It reads only append-only runtime receipts: SQLite stays
the canonical corpus and active fallback, Elasticsearch stays an unactivated
rebuildable shadow, Redis stays disposable acceleration, and Overwind stays a
reviewed-Card-only subscriber. Status opens no projection socket and writes no
state. The implemented Elasticsearch runtime can build and exhaustively verify
a closed shadow through literal loopback, but no production corpus-streaming
runner, alias executor, read router, or real-corpus benchmark is claimed.

The independent-evidence boundary now has three additional committed metadata
locks: six dated `20260701` Wiktionary members, the exact 33-member Tatoeba
weekly `2026-07-11` cohort, and pinned Wiktextract/Wikitextprocessor source
commits. `GET /v1/data-foundation/source-locks` and
`data source-locks status` validate and project those locks without network or
state writes. They do not download source bytes or claim Human authority.
Tatoeba expiry or any URL, length, `Last-Modified`, `ETag`, missing, extra, or
duplicate-member drift requires a new lock. Its absent publisher checksum and
the `cmn`-means-Mandarin product scope remain non-waivable Human decisions.
The exact Wiktextract fixture toolchain is now retained: pinned source archives
including Scribunto, CPython 3.12.11 arm64, a 31-wheel offline hash closure,
clean-install and repeated-build receipts, the exact public-domain NLTK English
word list, and six licensed golden fixtures. Fixture execution includes
an isolated package child process, fail-closed recursive process-tree RSS,
aggregate output, and wall-deadline enforcement with six fresh success
receipts and adversarial breach tests. The parent verifies a closed output
directory and binds every claimed role, filename, byte length, and SHA-256
through stable no-follow descriptors before publishing a receipt. The normal
success path contains a direct isolated-process spawn and no replaceable
application executor callback. Current executable custody comes from the
separate `release/wiktextract-boundary-manifest.json`; the dated Prototype
release packet is historical evidence only. Receipt publication directly
creates exclusive final-name intent, receipt, and commit files, fsyncs and
reverifies every transition, and binds the directory plus exact output and
control-file identities. No publication path unlinks, renames, or replaces a
name. Ambiguous failure preserves the transaction for exact recovery, and an
incomplete or altered transaction is never actionable. This assumes the
trusted launcher process, interpreter, standard library, and operating-system
boundary remain intact and does not claim resistance to arbitrary code
execution inside that process. A fresh tiny
full-dump run reproduces the two prior clean-run goldens and proves the inline
no-fork phase-two and thesaurus paths and forced Python BZip2 reader. Production extraction remains
blocked on the dated dump's complete same-XML dependency fixed point, exact
dated siteinfo companions, an exact local Commons sound-redirect map (or a
governed exclusion of redirected audio URLs), a bounded production-scale
memory envelope, streaming canonicalization, and backed-up source custody. See the
[independent source-lock contract](INDEPENDENT_SOURCE_LOCKS.md).

The exact Wiktionary lock now has a separate restart-safe acquisition plane.
`GET /v1/data-foundation/wiktionary-acquisition`, `data wiktionary status`, and
the Data Foundation browser panel expose the same redacted 18-member custody,
six-relation, rights, and readiness projection. Durable `plan`, `acquire`, and
`verify` jobs use exact non-resumable metadata GETs, validator-bound resumable
XML, permanent-failure quarantine, publisher SHA-1 plus local SHA-256 receipts,
offline relation revalidation, five-minute phase capacity gates, leases,
compare-and-set controls, and an atomic 18-of-18 inventory/cohort receipt.
Sealing holds one cohort-wide exclusive lock, deep-revalidates every artifact,
member receipt, relation receipt, and the closed managed namespace immediately
before publication, and rejects missing, extra, or symlinked active-custody
entries. CAS deduplication is counted separately from the 18 artifact
identities. Synthetic fixtures use a distinct lock ID, schema family, marker,
and storage root that production surfaces cannot accept. Ordinary status shows
receipt presence and current lengths without claiming a fresh deep rehash.
Final acquisition closure and the explicit `verify` worker each return a
single atomic hash-bound result from a canonical 18-member/six-relation deep
pass. It binds the canonical production lock ID/schema/digest,
`synthetic: false`, production receipt schemas, exact counts/bytes, and the
matching production vault; fixture or tampered evidence cannot complete a job
and cannot leave partial deep claims in the projection. Neither derives
completion from the conservative status projection.
Only `acquire` can receive explicit authority for the exact locked Wikimedia
HTTPS URLs. Callers cannot provide paths, URLs, mirrors, filenames, or `latest`
aliases. No production artifact has been admitted to the vault; the bounded
official-metadata recheck was in-memory selection evidence and created no
custody receipt. Any later acquired source custody remains non-queryable, unbacked-up,
promotion-ineligible, and not accepted for teaching. See
[exact core-six Wiktionary acquisition](WIKTIONARY_ACQUISITION.md).

A separate protected job ledger queues plan, exact locked-Wikimedia fetch,
staged build, and deep verification work, with compare-and-set cancel, resume,
and expired-lease recovery. API requests return after the append-only queue
entry is durable; a serialized leased worker owns the long phase and rechecks
live capacity at each boundary. The browser and JSON CLI use the same redacted
job model. These controls do not activate or roll back a snapshot, repair
lineage, accept caller URLs or paths, or make the unexecuted production refresh
real.

## Why the Opportunity Lab currently shows no production candidates

WikiDict supplies historical interwiki-title alignment and monolingual title
membership. It does not establish lexical sense identity, translation
equivalence, conventional expression status, usage, lexical absence, or
teaching truth.

Production readiness therefore reports all 30 directed comparisons as
`resource_gap`, with zero expression candidates. Independent lexical, usage,
morphology, pronunciation, and annotation sources are cataloged with rights
and backup obligations, but their bytes have not yet been acquired. Synthetic
fixtures test the algorithms and can never promote a production opportunity.

When qualified evidence exists, the pipeline:

1. preserves independently addressable entries, forms, senses, concepts,
   expressions, and entities;
2. runs eight versioned generator families without an English pivot;
3. filters namespaces, entities, artifacts, variants, coverage failures,
   unsupported claims, and counterevidence before classification;
4. classifies exact, MWE, broader/narrower/partial, colexified, productive
   grammar, paraphrase, borrowing, register, cultural, no-evidence, or
   resource-gap realizations;
5. applies only exact pair/domain held-out calibration, never borrowed
   calibration;
6. ranks with an inspectable integer learning-value vector, explicit
   uncertainty/review cost, pair/language/domain diversity ceilings, and
   deterministic ties; and
7. allows a curator to append a private, export-never triage decision.

The final marker has ten fail-closed gates: rights, integrity, sense, evidence,
calibration, bilingual review, value, Card readiness, unresolved obligations,
and marker action. Passing those gates produces a proposal-ready brief plus a
validated Card manifest, meaning graph, and Claim proposal. It does not create
an authoritative Card, publish, or set `accepted_for_teaching` true.

## Backup and offline custody

Full-data backup v3 closes the corpus, selected raw artifacts and metadata,
acquisition receipts, README/LICENSE custody, source catalogs, registered
slice/current/diff/query receipts, private/public event ledgers, the Card-plane
spool, managed data-foundation jobs, and the optional opportunity-evidence
index under exact SHA-256 member manifests. Restore is offline, staged,
exact-closure, and destructive only against an explicitly selected isolated
target. The lighter v2 owner backup remains backward compatible; v3 no longer
depends on a separate v2 bundle to recover decisions.

A same-device APFS copy-on-write backup is useful local recovery custody but is
truth-labeled `same_device_copy_not_device_loss_protection`. Device-loss
protection requires a verified destination on independently attested storage.
The synthetic release journey verifies populated private triage history, the
full schema-v4 score receipt, Card spool, managed job, evidence index, corpus
requery, and decision-projection rebuild after delete/restore.

The separate real historical operation produced a fully verified 72-member
v3 bundle totaling 49,630,505,512 logical bytes, with all members created as
same-device APFS clones. It was restored offline into an isolated owner-only
target; staged and installed recovery claims matched, and an independent deep
read-only historical oracle reported zero mismatches. After all verification
readers closed and before the final audit seal,
the exact restore target and its owner-only parent were deleted and independently
observed absent; the backup bundle remains retained. The bundle predates the
expanded v3 application-state closure, so verification labels its event
ledgers, Card-plane spool, opportunity index, and managed jobs
`legacy_v3_not_included`. It contains current-capacity debt receipts but no
current snapshot bytes. It also predates registered legacy-query provider
closure, so its query registration receipts do not prove that the sidecar
databases are restorable and cannot authorize activation. This proves exact
historical canonical-corpus recoverability, not freshness, complete
application-state or query-provider recovery, independent-device protection,
linguistic truth, or Card readiness. See the
[real backup/restore audit](audits/2026-07-16-wikidict-full-data-backup-restore.md).

The audited bundle is an owner-selected workspace-sibling destination, not a
member of the service-derived managed backup directory for the real state
root. Consequently, the live Data Foundation status truthfully reports its
managed backup state as `not_present`; the external audit does not rewrite that
projection. A distinct service-managed bundle can be created through the
documented CLI/API flow when the operator wants it surfaced there.

## Durable opportunity-to-Card flow

Ranking is non-storing by default. An explicit stored rank preserves the full
validated score receipt, not only its list projection. Compact UI/CLI mark
commands then resolve that immutable current receipt and the candidate's exact
stored `hapa.language.card-forge-content` packet. If every non-action gate
passes, marking appends a local-private/export-never decision and returns a
content-bound marker receipt. Drafting accepts only the exact latest marker.
Changing an explanation, context, pronunciation, or register packet makes the
marker stale and requires a new mark; missing content is reported rather than
invented.

## Operator path

From the repository:

```sh
export HAPA_LANGUAGE_STATE_ROOT=/path/to/hapa-language-state
python3 -m hapa_language doctor
python3 -m hapa_language init
python3 -m hapa_language data status
python3 -m hapa_language data current status
python3 -m hapa_language data source-locks status
python3 -m hapa_language data catalog
python3 -m hapa_language opportunities list
python3 -m hapa_language launch --open
```

Normal status, search, review, and candidate drafting remain local and work
with the network disabled. Fetch and import are managed, allowlisted jobs; no
API accepts arbitrary source URLs, raw uploads, or caller-selected filesystem
paths. Use dry-run first for acquisition, opportunity mutations, and backups.

## Deeper contracts

- [WikiDict acquisition](WIKIDICT_ACQUISITION.md)
- [Lossless legacy import](WIKIDICT_LEGACY_IMPORT.md)
- [Namespace and anomaly QA](WIKIDICT_NAMESPACE_QA.md)
- [Six-language slice seal](WIKIDICT_LANGUAGE_SLICES.md)
- [Current refresh route](WIKIDICT_CURRENT_REFRESH_BUILDER.md)
- [Independent lexical source and extractor locks](INDEPENDENT_SOURCE_LOCKS.md)
- [Corpus query core](CORPUS_QUERY_CORE.md)
- [Hybrid storage boundary](HYBRID_STORAGE.md)
- [Additional-language expansion](WIKIDICT_ETC_EXPANSION.md)
- [Opportunity discovery](OPPORTUNITY_DISCOVERY_PIPELINE.md)
- [Evaluation, value, ranking, and triage](OPPORTUNITY_EVALUATION_AND_REGISTRY.md)
- [Candidate-only Card forge](CARD_OPPORTUNITY_FORGE.md)
- [Full-data backup v3](FULL_DATA_BACKUP_V3.md)
- [Data-foundation release verification](DATA_FOUNDATION_RELEASE.md)
- [API](API.md) and [CLI](CLI.md)

The dated reports in `docs/audits/` bind exact evidence from their stated run.
They do not upgrade resource debt, fixture behavior, or candidate proposals
into linguistic or teaching truth.
