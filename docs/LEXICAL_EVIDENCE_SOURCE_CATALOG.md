# Lexical and corpus evidence source catalog

Status: implemented source-and-rights contract for
`hlang-lexical-evidence-source-catalog`

Reviewed: 2026-07-16

Hapa Language keeps each evidence role and license plane distinct. The frozen
CC0 WikiDict snapshot is an acquired title-alignment seed. It is not a lexical
dictionary, sense inventory, usage corpus, pronunciation authority, or human
judgment. Every richer source in the first catalog remains unacquired or
rights-blocked, so the application reports typed evidence debt and cannot
promote an expression opportunity from those entries.

The normative machine record is `data/evidence/source-catalog.json`. Its
validated content digest is
`d3c3761fac0407f2cebc51124ecbfb8bc6273e91ff29c6b1233c571538a999b5`.

## Role and coverage boundary

The catalog closes over English, Italian, Japanese, Chinese, Vietnamese, and
Korean. For each language it independently records:

| Role | Initial state | Promotion effect |
| --- | --- | --- |
| WikiDict alignment seed | Acquired and audited | Never promotes by itself |
| Lexical entry and sense | Planned | Evidence debt |
| Monolingual usage | Planned | Evidence debt |
| Parallel context | Coverage unknown | Evidence debt |
| Morphology | Coverage and rights unknown | Resource gap |
| Pronunciation | Coverage and per-file rights unknown | Resource gap |
| Bilingual annotation | Reviewers unavailable | Calibration/review unavailable |

The same planned state across languages is not a claim that coverage will be
equal. Acquisition must measure each edition, language, pair, domain, and time
slice. Missing data never becomes a zero count, a lexical-absence signal, or a
Card-ranking feature.

## Source families and rights

### WikiDict

The pinned 37-file WikiDict closure stays in its own CC0 plane. Its exact Git
commits, blobs, acquisition receipt, 579,179,529 source bytes, import receipt,
and parser audit are local. The namespace-QA policy is implemented, but this
catalog does not assume a real-data QA receipt until that separate gate has
completed. WikiDict contributes only `alignment_seed`. The catalog explicitly
sets `selected_for_promotion` to false.

### Wikimedia Wiktionary and Wikipedia dumps

Dated Wiktionary dumps are candidates for lexical entries, senses, forms,
labels, translations, and text pronunciation evidence. Dated Wikipedia dumps
are candidates for domain-labeled monolingual usage attestations. Wikimedia's
[dump licensing guide](https://dumps.wikimedia.org/legal.html) describes the
CC BY-SA/GFDL text boundary, per-page history/attribution needs, imported-text
exceptions, and separate media rights. Therefore:

- a dump date, publisher checksum, exact local SHA-256, edition, page/revision
  locator, and contributor-history locator are mandatory before import;
- Wiktionary and Wikipedia text stay outside the CC0 WikiDict plane;
- visible additional attribution for imported content is retained;
- images and audio are excluded unless each media item has independent rights
  closure; and
- no moving `latest` URL is an acceptable version.

### Kaikki / Wiktextract

[Kaikki raw data](https://kaikki.org/dictionary/rawdata.html) is a useful
machine-readable derivative, but its regular updates are moving artifacts. A
release input must bind the upstream Wiktionary dump date, exact Wiktextract
commits and configuration, derived-byte digest, extraction errors, and all
upstream attribution. It remains unacquired. The official page currently
describes a multi-gigabyte all-language extract, so capacity is preflighted
against the selected dated artifact rather than copied from a changing page.

### Tatoeba

Tatoeba sentence and translation-link exports are candidates for bounded usage
and parallel-context evidence. The [Tatoeba terms of
use](https://tatoeba.org/en/terms_of_use) describe a default CC BY 2.0 France
sentence license and the possibility of sentence-specific CC0/license state.
Every retained sentence must therefore preserve its author, exact license,
export snapshot, and translation-link direction. Audio is a different rights
plane. Tatoeba counts are not treated as language-comparable frequency.

### OPUS

[OPUS](https://opus.nlpl.eu/corpora) aggregates corpora from many domains and
rights holders. There is no collection-wide license assumption: every selected
corpus member must close its own release, upstream source, license,
attribution, retention, alignment method, domain, and takedown state. Until
then, OPUS is `rights_blocked` and cannot supply a ranking or calibration
feature.

### UniMorph

[UniMorph](https://unimorph.github.io/) publishes language-specific paradigm
datasets and explicitly displays source/license information per language.
Coverage, provenance, and rights vary. The catalog requires a schema revision,
exact language-repository commit, per-language source and license, and local
digest. Blank or unverified license information fails closed. Paradigms may
support variant search after acquisition; they do not establish contextual
sense or word-internal segmentation by themselves.

### Pronunciation media and human annotation

Wikimedia Commons audio is gated per file, creator, license, file-page revision,
and media digest. No recording is currently selected. Human annotations use an
append-only `local_private`, export-never plane with attributed reviewer and
consent scope. No bilingual reviewers have been recruited, and synthetic
fixtures can never be labeled gold.

## Acquisition and local-backup protocol

For any planned source, the order is fixed:

1. Select an explicit source member and immutable/datable version.
2. Close publisher checksum, local SHA-256, language/domain/time scope, source
   provenance, license, attribution, share-alike, export, retention, and backup
   obligations.
3. Run capacity preflight for download, compressed bytes, expanded bytes,
   temporary space, indexes, and an independent backup copy.
4. Acquire into the streaming artifact vault and verify exact bytes before any
   parser sees them.
5. Import into a source-specific immutable plane. Never merge rights metadata
   merely because two sources mention the same form or sense.
6. Build derived indexes deterministically with the network disabled.
7. Rebuild in an isolated state and compare content digests. Custody receipts
   remain a separate equality contract.
8. Export or back up only members whose exact obligations permit that action.

Unacquired sources have `version.value = null` and `digest.value = null`.
Validators reject invented pins, invented digests, global OPUS/UniMorph rights,
CC0/share-alike plane mixing, online query behavior, and any attempt to promote
the WikiDict seed.

## Capacity and rollout

The first rollout remains catalog-only. No new external bytes are downloaded by
this Card. The next acquisition Card must produce measured budgets; it may not
reuse the WikiDict 579 MB source-size oracle or assume compressed size equals
expanded/index/backup capacity. Recommended ordering is:

1. one bounded, dated lexical/sense fixture per language;
2. one bounded monolingual usage fixture per language and domain;
3. direct non-English parallel fixtures before any English-pivot aggregate;
4. per-language morphology only after license closure; and
5. pronunciation and private human review as separately governed planes.

This ordering supports safe candidate-only development while complete corpora
remain unavailable. It does not certify lexical coverage or scientific gap
confidence.

## Verification

```sh
python3 -W error::ResourceWarning -m unittest \
  tests.test_evidence_catalog tests.test_verification_schemas
```

The suite covers immutable loading, core-six role closure, deterministic digest,
unselected pin/digest truth, CC0/share-alike isolation, per-record and per-member
rights gates, local-private export-never annotations, symlink refusal, and
non-promoting failure mutations.
