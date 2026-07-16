# Data-foundation scale and security audit — post-restore run

Status: `passed`

Receipt SHA-256: `c92f605922e784b8f7853392dc4b074a6a7fc0b764725c4303aa1d06b369c658`

This is a distinct deep-scan run after the dated real restore completed. Its
machine receipt remains narrower than the restore evidence: it freshly rechecks
the frozen historical corpus and reads the backup control manifest, but it does
not perform or attest the restore operation itself.

## Frozen real oracle

- Physical data blobs: `27`; bytes: `579179529`; rows: `18882228`.
- Inventory rows: `37`; pair TSVs: `20`; wordlists: `7`.
- Literal ampersands: `43455`; rows containing U+FEFF/U+200B/U+00AD: `8/22/1`.
- Placeholder rows/facts/occurrences: `740/850/1135`; they remain retained and quarantined.

The English cross-shard zero-overlap value is a reviewed prior attestation,
explicitly not a fresh rederivation. Every other reported deep byte marker was
freshly counted read-only in this run. The historical oracle had zero
mismatches.

## Real full-data backup control

- Status: `manifest_digest_verified_read_only`; backup ID: `urn:hapa:language:full-data-backup:654c8e21-a3fe-4f40-a1b9-9b38d67bd0f1`; members: `72`.
- Control manifest SHA-256: `7cf9ddf6b99f45e396f1f61bc998da3a58d98f407adc3c245bbe28795f9a9b9a`; storage truth: `same_device_copy_not_device_loss_protection`.

This scale receipt hashes the backup control manifest only. Its
`manifest_digest_verified_read_only` status is not fresh full-member
verification and is not restore proof. The separate
[WikiDict full-data backup/restore audit](2026-07-16-wikidict-full-data-backup-restore.md)
owns the claims for full-member verification, isolated offline restore, exact
installed closure, and the restored-corpus requery. Same-device custody is not
device-loss protection.

## Blockers and limits

- None within this bounded report.

Archive and decompression-bomb rows are `not_applicable_by_design`: the tested
acquisition path has no archive extractor. That label is not a decompressor
safety claim.

The historical corpus proves physical custody and quarantine behavior only.
The synthetic matrix does not establish linguistic truth, human review,
production load, current-snapshot recovery, complete application-state
recovery, or independent-device disaster recovery.
