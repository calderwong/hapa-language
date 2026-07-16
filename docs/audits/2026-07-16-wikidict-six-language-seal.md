# WikiDict real six-language slice seal

Date: 2026-07-16

Board Cards: `hlang-wikidict-{en,it,ja,zh,vi,ko}-ingest`,
`hlang-wikidict-six-language-gate`

Status: sealed local engineering evidence

The production slice projector re-derived the current namespace QA and streamed
every imported source row in file order. It verified line numbers, byte offsets,
TAB framing, LF placement, raw and field hashes, reconstructed artifact
SHA-256, and Git-blob SHA-1 before applying the external physical acceptance
oracle. The read-only seal completed in 757.556 seconds without adding, updating,
or deleting a corpus row.

| Language owner | Physical files | Owned pair files | Wordlist files | Owned rows | Referenced source-pair files |
| --- | ---: | ---: | ---: | ---: | ---: |
| English | 7 | 5 | 2 | 8,784,746 | 3 |
| Italian | 6 | 5 | 1 | 3,333,907 | 3 |
| Japanese | 6 | 5 | 1 | 2,545,270 | 3 |
| Chinese | 6 | 5 | 1 | 2,529,794 | 3 |
| Vietnamese | 1 | 0 | 1 | 1,242,296 | 4 |
| Korean | 1 | 0 | 1 | 446,215 | 4 |

The single-import ownership plane closes exactly 27 data blobs,
579,179,529 bytes, and 18,882,228 physical rows. It contains 20 pair files and
seven physical wordlist shards, including the two English shards. The six owned
row totals sum exactly to the global total; no data file has zero or multiple
owners.

Coverage reports 20 of 30 ordered directions. Among 15 unordered pairs, six are
reciprocal, eight are one-way, and Vietnamese–Korean is absent. The ten missing
directions remain typed source-resource debt. They are not observations of
lexical absence.

The stable content SHA-256 is
`95ca8edfd32a23fc59407ac752f235dd3672de9fc5539c9f33c3b910f391e5c1`.
The custody receipt SHA-256 is
`9627eda096edc08d918bb1687bef7869d89a8b4867ec3781aa570fe67f5f7b36`,
and the terminal seal receipt SHA-256 is
`0fbfde396394edbf0729dcdab884d1fd3628e91048e6777f7d3497244a802608`.
The adjacent
[machine-readable audit](2026-07-16-wikidict-six-language-seal.json) retains
the per-language QA and manifest digests.

## Truth boundary

Every legacy row still has unknown numeric namespace and is ineligible for
discovery, gap jobs, and Card jobs. Exact source titles are monolingual
membership or interwiki-title-alignment evidence only. The seal infers no
script, variety, lemma, morphology, tokenization, lexical sense, translation
equivalence, cultural authority, or teaching acceptance. Those obligations
remain in the current snapshot, independent lexical/usage evidence, bilingual
review, and Card governance planes.
