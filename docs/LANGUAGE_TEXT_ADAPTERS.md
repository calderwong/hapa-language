# WikiDict language text adapters

Status: M7 implementation contract
Board card: `hlang-language-text-adapters`
Implementation: `hapa_language/language_adapters.py`
Tests: `tests/test_language_adapters.py`

## Purpose

The shared adapter turns one already-decoded, exact WikiDict title into a
source-preserving lookup projection. It supports the six initial languages and
an immutable registry expansion path. It does not turn a Wikipedia title into
a lexical analysis.

The boundary is:

```text
exact UTF-8 title + explicit BCP-47 tag
  -> exact runtime-independent source identity
  -> runtime-identified NFC/casefold search keys
  -> conservative, exact-round-trip orthographic spans
  -> whole-text Unicode diagnostics
  -> optional caller-supplied, evidenced variants
```

No stage claims translation equivalence, lexical absence, a lexical sense, or
permission to teach.

## Identity and reproducibility

Every result keeps:

- `source.exact_text`, exact UTF-8 byte length, and exact UTF-8 SHA-256;
- separately derived NFC and NFC-plus-casefold strings and digests;
- the adapter algorithm, registry version/digest, Python implementation and
  exact Python version, Python cache tag, and `unicodedata.unidata_version`;
- a projection digest that is comparable only when `adapter_identity_id` is
  identical.

Exact source SHA-256 is runtime-independent. Derived normalization,
case-mapping, whitespace grouping, and Unicode diagnostics can change with a
runtime/Unicode-data upgrade. They are rebuildable indexes, not source custody.
NFC/casefold is explicitly `lossy: true`, `reversible: false`, and
`source_preserved: true`. The adapter never trims whitespace, removes format
characters, repairs `@@@u0026`, unescapes ampersands, applies NFKC, or replaces
the exact title with a lookup key.

The verified legacy edge cases remain inspectable in exact identity, including
U+200B ZERO WIDTH SPACE, embedded U+FEFF, U+00AD SOFT HYPHEN, literal `&`, and
literal `@@@u0026`.

## Language and script registry

The core registry owns exactly six primary language policies: `en`, `it`,
`ja`, `zh`, `vi`, and `ko`. A BCP-47 tag may declare a script, region, or
variant subtag, and the adapter preserves those declarations separately:

- `zh` has `declared_script: null` and `unknown_not_inferred`;
- `zh-CN` still has no declared script; the region never implies Hans;
- `zh-Hant-TW` retains explicit Hant and TW declarations;
- a script must be in that primary language's explicit script registry.

The bounded parser intentionally rejects extlang, extension, and private-use
subtags until a versioned registry policy owns their semantics. It does not use
likely-subtag data, infer a variety from a region, validate a declared script
against title characters, or rewrite a tag based on the text.

Additional languages use copy-on-write registration:

```python
from hapa_language.language_adapters import CORE_REGISTRY, LanguageSpec

registry = CORE_REGISTRY.with_language(
    LanguageSpec("fr", "French", "orthographic_spans", ("Latn",)),
    registry_version="hapa.language.text-adapter-registry.core-six-plus-fr.v1",
)
result = registry.adapt("fr-CA", "l'heure bleue")
```

The core singleton is unchanged. Expansion requires a unique primary language,
a new registry version, an explicit segmentation policy, and a sorted explicit
script list. There is no six-language-only result schema.

## Six-language policy matrix

| Language | Derived segmentation | What it does not claim |
| --- | --- | --- |
| English | Exact alternating whitespace/non-whitespace orthographic spans; apostrophes and hyphens stay in the surface span | word, lemma, inflection, clitic, or compound analysis |
| Italian | Same conservative surface spans as English | word, lemma, inflection, elision/clitic, or compound analysis |
| Japanese | One whole-text span plus Han/Hiragana/Katakana/Latin diagnostic counts | tokenization, reading, transliteration, lemma, or inferred script tag |
| Chinese | One whole-text span plus Han/Latin diagnostic counts | word segmentation, Hans/Hant classification, variety, or inferred script tag |
| Vietnamese | Exact alternating whitespace and Vietnamese orthographic spans | each space-delimited span is a word, or a multisyllabic expression has been segmented lexically |
| Korean | Exact alternating whitespace and eojeol orthographic spans | eojeol equals word, or any morpheme/lemma analysis |

Every segment carries code-point and UTF-8 byte offsets, exact text, a reasoned
interpretation, and reconstructs the input byte-for-byte after UTF-8 encoding.
No adapter exposes a universal whitespace token/word count. Downstream M8 gap
logic must not compare raw title span counts as evidence of expression absence.

The Unicode diagnostic buckets are deliberately named diagnostics, not the
Unicode Script property and not linguistic classification. They report
whole-text counts for bounded Han, Hiragana, Katakana, Hangul, Latin, marks,
common characters, whitespace, and other characters, plus general-category
and exact format-code-point counts. They never validate or infer the BCP-47
script field.

## Explicit lexical and variant evidence hooks

The adapter generates no variant, transliteration, reading, lemma, inflection,
clitic, compound, or spacing relationship. A later lexical-evidence source may
supply one explicitly:

```python
result = registry.adapt(
    "ja",
    "珈琲",
    explicit_variants=[
        {
            "text": "コーヒー",
            "relation": "reading",
            "evidence_id": "lexical-evidence:reviewed:123",
        }
    ],
)
```

Each record is closed to `text`, `relation`, and `evidence_id`; retains exact
identity and derived search forms; says `inferred: false`; and identifies its
authority as caller-supplied explicit evidence. Missing evidence, unknown
relations, duplicate records, and extra fields fail closed. These hooks do not
validate the truth or authority of the evidence ID—that belongs to the M8
lexical evidence catalog and review gates.

Supported relation labels are lookup plumbing only:

- `orthographic_variant`, `script_variant`, `spacing_variant`;
- `transliteration`, `reading`;
- `lemma`, `inflected_form`, `clitic_form`, `compound_variant`.

Their presence does not promote a WikiDict row or an expression opportunity.

## Example result boundary

```python
from hapa_language.language_adapters import adapt_text

result = adapt_text("zh-CN", "漢字")
assert result["source"]["exact_text"] == "漢字"
assert result["language"]["declared_script"] is None
assert result["language"]["script_status"] == "unknown_not_inferred"
assert result["derived_search"]["reversible"] is False
assert result["segmentation"]["word_count_available"] is False
assert result["truth_boundary"]["lexical_analysis_claimed"] is False
```

## Failure and downstream-use rules

- Invalid UTF-8 text, malformed tags, an unregistered primary language or
  script, duplicate registrations, and malformed explicit variants raise a
  `LanguageAdapterError` with a stable `code`.
- An unregistered language is an expansion/resource task, never an empty
  successful lookup and never evidence of a language gap.
- Exact source identity can be compared across runtime upgrades. A derived
  projection digest cannot be compared across different adapter identities.
- M7 ingestion may persist these projections as rebuildable lookup data, but
  it must retain parser file/line/raw-byte custody independently.
- M8 lexical, morphology, script/variety, corpus, and human-review sources own
  stronger analyses. They must cite evidence and cannot back-fill those claims
  into exact WikiDict source identity.
- No adapter output creates a graph equivalence edge, opportunity, Card,
  accepted-for-teaching state, or publication event.

## Verification coverage

Focused tests cover:

- all six positive/negative adapters and immutable expansion;
- explicit/unknown Chinese script behavior and malformed BCP-47 tags;
- exact U+200B/U+FEFF/U+00AD/ampersand/marker preservation;
- NFC/casefold lossiness and runtime/Unicode adapter identity;
- UTF-8/code-point offset round trips;
- English/Italian apostrophes and compounds without lexical inference;
- Vietnamese spacing, Korean eojeol, and Japanese/Chinese whole-text policy;
- explicit-evidence variants and malformed/duplicate rejection;
- deterministic JSON-serializable output and projection digest.
