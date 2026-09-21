# Broad false-friend and sound-alike discovery

Status: local research/discovery pass, not a teaching release.
Owner: Hapa Language. Board: `hapa-app-hapa-language`.
Human priority, 2026-09-20: the pilots are sufficient; prioritize a large target
pool over more elaborate lessons. Discovery leads do not need Card forging.

## Use it

Open `/discovery` in the running Language app. Select either/both languages,
match method, meaning-overlap signal, or an exact word on either side. Results
are paginated, source-linked, and downloadable one page at a time as JSON.
The original senses, pronunciation variants/tags and source-row hashes are
available inside each result. Nothing on this page accepts a claim, creates a
Card, awards XP, sends a translation or writes learner evidence.

The same query is available through authenticated
`GET /v1/discovery-targets` (query parameters `language`, `other_language`,
`channel`, `semantic`, `word`, `offset`, `limit`) and:

```sh
python3 -m hapa_language discovery-targets --language en --other-language de --word gift
python3 -m hapa_language discovery-targets --channel IPA-one-edit --semantic low-gloss-overlap
```

Defaults: 30 results, maximum 100. Exact word lookup is NFC/case-folded, not
fuzzy. Pair filters are unordered. Query work has a 15-second SQLite deadline;
an expensive query fails visibly and can be narrowed. Missing data reports
`unavailable`, never an empty successful scan.

The default database is `STATE_ROOT/discovery/targets.sqlite3`. An operator can
set `HAPA_LANGUAGE_TARGET_DATABASE` to a different explicit discovery database,
including when using an isolated demonstration state root. API callers cannot
select arbitrary files. This is a separate, read-only research projection,
not activation of the application corpus or a learner/public ledger migration.

## Input and rights

This pass uses the [Kaikki raw English-edition Wiktextract
extract](https://kaikki.org/dictionary/rawdata.html), which contains entries
for many languages with definitions in English. The source page on acquisition
reported a 2026-09-02 Wiktionary dump, extracted 2026-09-16. The retained gzip's
SHA-256, line numbers and exact raw-line hashes bind the actual consumed bytes;
the mutable download URL alone does not identify a snapshot.

Attribution: **Wiktionary contributors; extraction by Tatu Ylonen / Kaikki.org /
Wiktextract**. Derived definition data retains
[CC BY-SA 4.0](https://creativecommons.org/licenses/by-sa/4.0/), original entry
links and contributor-history access. Hapa's MIT code license does not
relicense dictionary content. Examples/quotations and media bytes are not
copied into the discovery projection. Audio URLs, where present, are pointers
only; media has its own rights and has not been downloaded or evaluated.
See [Wiktionary's source-rights notice](https://en.wiktionary.org/wiki/Wiktionary:Copyrights).

The retained gzip and all generated databases/exports stay outside Git. The
SQLite projection preserves all retained senses and their tags, not only the
first gloss displayed in the browser. Multiple parts of speech/etymologies of
the same language and exact word are grouped, not silently discarded.

## Four broad match channels

| Channel | Rule | Important boundary |
| --- | --- | --- |
| `spelling` | NFC + case folding, equal whole headwords | Case folding is a heuristic; case and original text remain visible |
| `accent-folded-spelling` | NFD + removal of combining marks after case folding | Accents can change meaning/pronunciation; never label this exact spelling |
| `IPA-match` | Equal source IPA keys, omitting stress and syllable separators | Keeps tones, length and diacritics; equal notation is not recorded-audio equality |
| `IPA-one-edit` | One insertion/deletion/substitution in normalized IPA strings, 4–12 Unicode codepoints | A broad lead generator, not phonetic-feature distance or perceptual validation |

All eligible languages participate, not only English comparisons. Historical,
constructed and sparsely covered language labels remain in the data and count
as labels, not a claim of modern-language proficiency coverage. Proper names,
characters/symbols/affixes, translingual entries, headwords outside 2–64
characters, and senses that merely point to inflections/alternative forms are
excluded. Single-character words and inflected-form false friends therefore
remain a known expansion opportunity.

Spelling and equal-IPA groups have no language top-N cutoff. Near-IPA matching
uses deletion-signature indexing; groups with more than 128 distinct originals
are skipped and counted, avoiding pathological fan-out. The pair primary key
deduplicates matches from multiple channels/variants. Candidate IDs hash the
two stable language/headword identities; changing source content changes the
snapshot/evidence, not the pair identity. These IDs are **lead IDs, not Card
IDs**, and confer no public custody or publication state.

## Triage, not automatic semantic judgment

English-gloss text provides an inexpensive first sorting signal:

- `shared-gloss-evidence`: at least one identical simplified English gloss;
- `low-gloss-overlap`: no identical gloss and less than 20% overlap relative to
  the smaller set of non-stopword gloss tokens;
- `meaning-overlap-unresolved`: everything else.

This is deliberately not called a false-friend classifier. Synonyms,
paraphrases, incomplete dictionaries and polysemy can defeat it. Identical
glosses may coexist with different additional senses (partial false friends).
English is a **source/triage bias in this pass**, not the product's universal
meaning pivot. No absence claim is inferred from missing entries or IPA.

Visible queue priority: low overlap +45, unresolved +20, shared +0; spelling
+25 or accent-folded spelling +18; equal IPA +25 or near IPA +15; historical
label −15; any archaic/obsolete/rare/dated/historical sense tag −10; headword
under three characters −10. Floor zero; deterministic identity tie-break.
This crude editorial score is not scientific confidence, actual word frequency,
pedagogical value, acoustic similarity or community review. Usage-frequency
corpora and a blinded bilingual precision sample are the next quality step.

## Reproduce / extend

Use a fresh database per source snapshot; the importer refuses overwrite.
Download is a separately bounded operator step. The miner is offline,
single-process, standard-library Python with no children or model calls.

```sh
python3 -m hapa_language.target_mining ingest SOURCE.jsonl.gz OUTPUT/targets.sqlite3 --dump-date 2026-09-02 --extraction-date 2026-09-16
python3 -m hapa_language.target_mining mine OUTPUT/targets.sqlite3
python3 -m hapa_language.target_mining finalize OUTPUT/targets.sqlite3
python3 -m hapa_language.target_mining query OUTPUT/targets.sqlite3 --language it --word casino
```

Finalization produces `summary.json`, `coverage.csv` and `targets.csv.gz` next
to the database. CSV includes every unique pair, brief gloss previews (700
characters per side), original IPA, source links, source digest and truth
label. Full untruncated retained evidence lives in SQLite/query JSON. Text
beginning with spreadsheet formula characters is quoted with a leading
apostrophe. Keep attribution/license with derivatives. No full JSONL expansion
or bulk audio download is required.

Operational stages are `importing → imported → mining → mined → ready`.
Interrupted builds remain incomplete; do not serve them as ready or overwrite
them blindly. This first-pass batch tool does not promise resumable acquisition,
source authenticity beyond HTTPS plus local byte hashes, calibrated precision,
automatic source refresh, app backup integration, Card forging or publication.

Maintenance: changing a source, normalization, filter, score or coverage bound
requires rerunning the small synthetic tests and source-linked audit, updating
this contract and the closed docs manifest, then Wiki/Second Brain/board
writeback. Preserve older snapshots rather than rewriting lead evidence.
