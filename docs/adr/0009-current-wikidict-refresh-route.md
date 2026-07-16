# ADR 0009 — Current six-language WikiDict refresh route

Status: accepted

Decision date: 2026-07-15

Board card: `hlang-wikidict-refresh-adr`

Machine decision lock:
[`wikidict-refresh-decision.v1.json`](wikidict-refresh-decision.v1.json)

Fixture proof:
[`wikidict-refresh-parity.v1.json`](fixtures/wikidict-refresh-parity.v1.json)

## Context

The pinned 2016 WikiDict repositories are a useful immutable bootstrap and
regression baseline. They are not a current dictionary. They contain CC0
Wikipedia interwiki-title pairs and article-title lists, but no QIDs, numeric
namespace field, redirect relation, lexical senses, usage evidence, or source
dump revision. They cover 20 of the 30 directed pairs among `en`, `it`, `ja`,
`zh`, `vi`, and `ko`; every direction whose target is Vietnamese or Korean is
absent.

The current refresh must restore a reproducible six-language topic graph without
turning a title alignment into lexical equivalence. It must retain QID, exact
title bytes, numeric namespace, canonical/redirect state, source file identity,
and enough custody evidence to rebuild offline. It must also fit this workstation
and coexist with the frozen legacy seed.

The decision was made from official Wikimedia interfaces and dated dump facts:

- the [MediaWiki `page` table](https://www.mediawiki.org/wiki/Manual:Page_table)
  supplies stable page IDs within a dump, numeric namespace, exact stored title,
  and `page_is_redirect`;
- [`page_props`](https://www.mediawiki.org/wiki/Manual:Page_props_table)
  joins to `page.page_id` and exposes the `wikibase_item` page property used here
  as the QID;
- the [redirect table](https://www.mediawiki.org/wiki/Manual:Redirect_table)
  maps a redirect page ID to a target namespace and title;
- [`langlinks`](https://www.mediawiki.org/wiki/Manual:Langlinks_table) records a
  source page, target language, and target title, but no target page ID or QID;
- [Wikibase JSON](https://doc.wikimedia.org/Wikibase/master/php/docs_topics_json.html)
  distinguishes an Item ID, sitelinks, labels, and entity aliases;
- [Wikidata database downloads](https://www.wikidata.org/wiki/Wikidata:Database_download)
  describe weekly line-oriented entity JSON and CC0 structured-data terms, while
  [Wikidata data access](https://www.wikidata.org/wiki/Wikidata:Data_access)
  warns that complete dumps are unsuitable under material storage, bandwidth,
  or compute constraints;
- [Wikimedia data dumps](https://meta.wikimedia.org/wiki/Data_dumps) documents SQL
  table dumps, and the
  [Wikimedia Terms of Use](https://foundation.wikimedia.org/wiki/Policy:Terms_of_Use)
  define the applicable project-content licensing boundary.

All dump measurements below came from the six official dated
`20260701/dumpstatus.json` records after the required jobs reported `done`. No
bulk dump was downloaded.

## Options

| Route | QID | Namespace 0 | Redirects and aliases | Six-language / vi–ko | Measured source bytes | License boundary | Decision |
| --- | --- | --- | --- | --- | ---: | --- | --- |
| Frozen legacy WikiDict seed | None | Title prefixes and legacy filtering only; numeric namespace was not retained | Redirect state was not retained | 20/30 directions; vi and ko cannot be targets | 579,179,529 raw Git-blob bytes for the audited pair files and wordlists (not a compressed transfer size) | Exact repository artifacts are CC0 | Preserve as immutable fallback and regression baseline; not current coverage |
| Six per-wiki `page + page_props` dumps, with `redirect` required | Direct `wikibase_item` value on the canonical page | Exact `page_namespace = 0` | `page_is_redirect` plus `redirect.rd_namespace/rd_title`; redirects are stored as page aliases, not Wikidata aliases | A shared QID can join every observed language, including vi↔ko | **4,333,272,398 compressed bytes** for 18 dated gzip files | Wikimedia project terms; do not relabel the current snapshot CC0 | **Selected** |
| Six per-wiki `page + langlinks` dumps, with `redirect` required | None | Source and resolved target can be checked through each wiki's page table | Same redirect supplement is required; target title can be stale or resolve differently | Direct links can include vi↔ko | 5,435,259,546 compressed bytes for 18 dated gzip files | Wikimedia project terms; do not relabel CC0 | Reject as primary: larger and loses the stable cross-wiki QID join; retain as a later audit source if separately budgeted |
| Full Wikidata entity JSON | Direct Item ID and six sitelinks | Sitelink title has no numeric Wikipedia namespace field | Entity aliases are not Wikipedia redirect pages; a per-wiki page/redirect join is still required | Six sitelinks can cover vi↔ko | Latest diagnostic HEAD on 2026-07-16: 102,222,056,434 compressed bzip2 bytes or 154,805,551,356 compressed gzip bytes | Wikidata main/Property/Lexeme/EntitySchema structured data is CC0; other namespaces differ | Reject on this host: compressed source plus parsing, index, backup, and reserve cannot fit safely; it still does not close namespace/redirect semantics alone |

The option sizes include the `redirect` table wherever redirect/alias semantics
are claimed. Downloading all four per-wiki tables (`page`, `page_props`,
`redirect`, and `langlinks`) would be 6,121,236,609 bytes, but `langlinks` is not
part of the selected acquisition set.

## Decision

Build the current graph from one common, dated Wikimedia snapshot:
`20260701` for `enwiki`, `itwiki`, `jawiki`, `zhwiki`, `viwiki`, and `kowiki`.
For each wiki, acquire exactly its `page.sql.gz`, `page_props.sql.gz`, and
`redirect.sql.gz` files. Join `page_props.pp_page = page.page_id`, retain only
`pp_propname = wikibase_item`, and group eligible canonical pages by exact QID.
The QID is an external topic identity and lineage anchor; it is never a lexical
sense or translation-equivalence assertion.

### Page and QID rules

1. Preserve source title bytes exactly. Display/NFC/search forms are derived and
   cannot replace source identity.
2. A canonical graph member must have numeric `page_namespace = 0`,
   `page_is_redirect = 0`, and one syntactically valid `wikibase_item` QID.
3. A QID observed in two or more selected languages yields directed
   `interwiki_title_alignment` observations for every ordered language pair in
   that observed set. A six-language QID yields 30 directed observations,
   including `vi→ko` and `ko→vi`.
4. A same-wiki duplicate canonical page for one QID, malformed QID, missing page,
   or conflicting page property is quarantined. It is never selected by arrival
   order.
5. A page without `wikibase_item` remains measured coverage, not a mapping and
   not evidence that another language lacks an expression.

### Redirect and alias rules

`page_is_redirect = 1` identifies an alias-page candidate. The `redirect` row
must resolve to an existing canonical namespace-0 page in the same dated wiki,
and that target must own the QID. The alias record preserves its own page ID,
exact title, target namespace/title, QID inherited through the resolved target,
and `alias_kind = wikipedia_redirect`.

Broken, cyclic, cross-namespace, conflicting, or over-budget redirect chains are
quarantined. The builder must not guess-repair them. A Wikipedia redirect alias
must not be merged with a Wikidata entity alias: the two have different sources
and semantics.

### License rules

The frozen repository seed retains its exact CC0 custody evidence. The selected
per-wiki SQL artifacts and current derived snapshot retain the applicable
Wikimedia project source URLs, date, terms, and attribution metadata. The
builder must not copy the seed's CC0 label onto the current snapshot. Hapa's
derived graph keeps per-artifact license provenance, and any redistribution
requires a separate rights/compliance gate. These legal labels do not turn a
title or QID relation into linguistic evidence.

## Immutable acquisition contract

The machine decision lock enumerates all 18 selected files with exact dated URL,
byte length, official SHA-1, source job, and observed `dumpstatus.json` digest.
Acquisition must:

1. refuse `latest`, redirects to a different date, unlisted files, non-HTTPS
   sources, incomplete jobs, and any manifest drift;
2. persist the exact dated `dumpstatus.json` bytes in the artifact vault;
3. stream each file to an owner-only partial object with bounded memory;
4. verify exact byte length and official SHA-1 before computing and pinning a
   local SHA-256 custody digest;
5. publish only the verified content-addressed object, never partial bytes;
6. bind the later import receipt to both the official SHA-1 and local SHA-256.

The official dump supplies SHA-1, not SHA-256. Because this ADR intentionally
does not download 4.33 GB, the local SHA-256 fields remain an acquisition
obligation rather than a fabricated value.

## Capacity preflight and budgets

Measured at `2026-07-16T05:35:34Z` UTC (`2026-07-15 22:35:34 PDT`) on the
target macOS host:

- free bytes on the application data volume: `221,661,609,984` (206.44 GiB);
- physical memory: `549,755,813,888` bytes (512 GiB);
- logical CPUs: 32.

The selected route passes the frozen preflight only while every bound below is
true:

| Resource | Hard budget |
| --- | ---: |
| Selected compressed artifacts | 8 GiB ceiling; pinned set is 4.04 GiB |
| Staging/decompression/temp | 24 GiB ceiling |
| Final corpus/index growth attributable to this refresh | 32 GiB ceiling |
| One full-data backup bundle and its working headroom | 48 GiB ceiling |
| Untouched operating/free-space reserve | 64 GiB |
| Minimum free space before acquisition | 176 GiB |
| Process RSS | 8 GiB; parsing must stream in bounded chunks |
| I/O chunk | 8 MiB maximum |
| Fetch / transform / backup / end-to-end | 6 h / 12 h / 6 h / 24 h |

The peak allocation budget is 112 GiB; adding the 64 GiB reserve produces the
176 GiB start gate. Any ceiling, deadline, checksum, or free-space breach stops
the staged run and leaves the prior active snapshot untouched. Passing this
capacity plan is permission to attempt the later builder, not proof of measured
production size or duration.

### Live macOS accounting amendment

The dated measurement above remains decision provenance, not reusable live
capacity. The implemented v2 preflight appends a content-addressed observation
with separate volume total, immediately free, optional macOS
important-usage-available, estimated reclaimable, build peak, untouched
reserve, measurement time, and five-minute expiry fields.

When Foundation returns a consistent positive important-usage value, that value
may satisfy the 176 GiB start gate only while immediately free space independently
preserves the full 64 GiB reserve. If Foundation is absent, unsupported, returns
zero, or disagrees with immediately free space, no reclaimable capacity is
credited and the conservative 176 GiB immediately-free check remains in force.
Thus System Settings' purgeable estimate can be disclosed without converting a
prediction into durable free bytes.

Capacity observations are append-only and expiring. An old failed receipt
remains audit evidence but is not a permanent current blocker; an expired pass
cannot authorize a new phase. Production acquisition and build entry points
rerun the same live preflight, and long transforms continue to enforce the
untouched reserve and allocation ceilings while they run. This amendment does
not change any byte budget in the machine decision lock.

The full Wikidata diagnostic object alone would consume 46–70% of measured free
space before decompression, indexing, or backup. It therefore fails this gate.
No `latest` Wikidata URL may be converted into an acquisition pin.

## Fixture-scale parity proof

The synthetic six-language fixture contains one QID with one canonical
namespace-0 page and one redirect alias per language, plus a namespace-1 page
that must be excluded. The focused test independently projects:

- the selected `page + page_props + redirect` route;
- the `page + langlinks + redirect` comparison;
- the full Wikidata sitelink comparison.

All three produce the same 30 canonical directed topic edges, including both
Vietnamese–Korean directions. Only the selected route simultaneously retains
the QID, numeric namespace gate, and Wikipedia redirect aliases. The full
Wikidata fixture's entity aliases remain separately typed. This is a parser and
custody parity proof over synthetic data; it is not a claim about live dump
coverage, lexical meaning, or pedagogy.

## Activation, rollback, and fallback

The current refresh is built under a new immutable snapshot ID. The frozen
legacy snapshot remains readable and active while fetch, parse, quarantine,
coverage, deterministic rebuild, backup-v3, and network-disabled query gates
run. Activation is a compare-and-swap of the active snapshot pointer only after
all required artifacts and receipts verify. It never mutates or deletes the
legacy bytes.

On interruption, checksum failure, capacity breach, schema failure, incomplete
language/QID coverage, nondeterministic rebuild, or failed backup/restore, the
staged current snapshot is marked failed/quarantined and the active pointer stays
on legacy. After activation, rollback appends a new pointer decision to the
legacy snapshot; it does not rewrite history. UI, API, and CLI must disclose
`legacy_stale`, `current_staged`, `current_active`, `partial`, `quarantined`, and
`rollback_active` truth states.

The safe fallback never pretends that the frozen seed is current, never fills
missing Vietnamese/Korean targets by inference, and never converts a resource
gap into a learning Card.

## Consequences

- The later builder has a small, exact 18-file acquisition set and a capacity
  gate that fits the measured host.
- Current six-language topic coverage gains stable QID joins, numeric namespace
  filtering, and separately typed Wikipedia redirect aliases.
- `langlinks` can later corroborate or audit topology but is not required for
  the primary graph.
- Full Wikidata remains a possible future route on a host with a separately
  evidenced storage/index/backup budget; this ADR does not authorize it here.
- Title/QID topology stays weak seed evidence. Lexical-sense and independent
  usage evidence remain mandatory before an expression-gap hypothesis.
