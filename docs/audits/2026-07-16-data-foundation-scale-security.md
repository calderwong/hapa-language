# Data-foundation scale and security audit

Status: `passed_with_external_blockers`

Receipt SHA-256: `89b06d29ddcec8638d59252946b96ed05b96e9e724cdfcf54f65d4ca35a5eaae`

## Frozen real oracle

- Physical data blobs: `27`; bytes: `579179529`; rows: `18882228`.
- Inventory rows: `37`; pair TSVs: `20`; wordlists: `7`.
- Literal ampersands: `43455`; rows containing U+FEFF/U+200B/U+00AD: `8/22/1`.
- Placeholder rows/facts/occurrences: `740/850/1135`; they remain retained and quarantined.

The English cross-shard zero-overlap value is a reviewed prior attestation, explicitly not a fresh fast-run rederivation. All other deep byte markers are freshly counted when deep scan is enabled.

## Blockers and limits

- `real_full_data_backup_unavailable`: the concurrent full-data backup destination does not yet exist

Archive and decompression-bomb rows are `not_applicable_by_design`: the tested acquisition path has no archive extractor. That label is not a decompressor safety claim.

The historical corpus proves physical custody and quarantine behavior only. The synthetic matrix does not establish linguistic truth, human review, production load, or independent-device disaster recovery.
