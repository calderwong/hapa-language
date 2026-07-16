# WikiDict historical full-data backup and offline restore audit

Status: `verified_historical_same_device_offline_restore`

Reviewed: 2026-07-16

Restore verified: `2026-07-16T16:58:30Z`  
Final audit sealed: `2026-07-16T17:02:54Z`

Audit SHA-256: `9084ade56fffc6e2f8aafe3702a3d1fa10d7672cb0d5371de9024fdb38a1b9c5`

## Outcome

The frozen historical WikiDict data foundation has a fully verified
`hapa.language.full-data-backup.v3` bundle and a successful isolated offline
restore. The bundle contains 72 members and 49,630,505,512 logical bytes. Its
manifest SHA-256 is
`7cf9ddf6b99f45e396f1f61bc998da3a58d98f407adc3c245bbe28795f9a9b9a`.
All 72 members were created with APFS copy-on-write clones, so the exact storage
truth is `same_device_copy_not_device_loss_protection`.

The first restore request failed safely with `foreign_directory_owner`: its
direct parent was owned by uid 0 rather than the effective owner uid 501. The
failure occurred before a restore stage was created. No timestamp was retained
for that preflight rejection, and this audit does not invent one.

The second request used an owner-controlled parent, set `offline=true` and
`replace=false`, fully verified the bundle, reconstructed all members in a
sibling stage, re-derived the staged managed-state claims, installed the exact
tree, and re-derived the installed claims. The built-in receipt reports
`ok=true`, 72 members, the expected backup and manifest identities, and the
four truthful empty planes: coverage, search, opportunity, and decision.

## Independent restored-target evidence

The restored target was opened independently with SQLite
`mode=ro&immutable=1`, `query_only=ON`. Full integrity and foreign-key checks
returned `ok` and zero violations. The SQLite application ID is 1212957522 and
the restored schema version is 3.

The restored filesystem has exactly the 72 manifest paths, zero missing or
unexpected paths, zero symbolic links, and zero multi-link regular files. It
contains 33 raw artifact objects and 33 matching metadata records. Neither the
WikiDict active pointer nor its diff-receipt mirror exists.

The independent deep historical oracle returned `verified`, zero mismatches,
and receipt SHA-256
`42f096598deaeb9221a966e6853cfb7a7c9d9602cbc60a406c9481ed00bfff31`.
All byte-marker values except the English cross-shard relation were freshly
re-derived from the restored database. The English zero-overlap relation
remains explicitly labelled `reviewed_attestation_not_fresh_rederivation`.

| Inventory fact | Restored value |
| --- | ---: |
| Physical data blobs | 27 |
| Logical inventory rows | 37 |
| Source bytes | 579,179,529 |
| Physical rows | 18,882,228 |
| Pair TSV / wordlist blobs | 20 / 7 |
| Observation / duplicate / conflict rows | 18,882,184 / 44 / 0 |
| Placeholder rows / facts / occurrences | 740 / 850 / 1,135 |
| Literal ampersands | 43,455 |
| U+FEFF / U+200B / U+00AD rows | 8 / 22 / 1 |
| Maximum row payload | 480 bytes |

| Language owner | Files | Owned pair files | Wordlists | Owned rows |
| --- | ---: | ---: | ---: | ---: |
| English | 7 | 5 | 2 | 8,784,746 |
| Italian | 6 | 5 | 1 | 3,333,907 |
| Japanese | 6 | 5 | 1 | 2,545,270 |
| Chinese | 6 | 5 | 1 | 2,529,794 |
| Vietnamese | 1 | 0 | 1 | 1,242,296 |
| Korean | 1 | 0 | 1 | 446,215 |

Namespace QA restored 4,886,413 namespace facts, 850 anomaly facts, and 309
reciprocal-disagreement facts. Discovery, gap-job, and Card-job eligibility are
all zero. The restored plane row counts are snapshot 38, import 18,882,257, QA
4,887,573, and zero for coverage, search, opportunity, and decision.

Historical topology remains 20 of 30 ordered resources: six reciprocal
unordered pairs, eight one-way pairs, and one absent unordered Korean–Vietnamese
pair. The ten unavailable directions are source-resource debt, never lexical
absence evidence.

Two restored current-refresh debt receipts both report `capacity_blocked` /
`current_capacity_gate_failed`, `production_current_fabricated=false`, and
`queryable=false`. No current snapshot or freshness claim exists.

## Scope and nonclaims

The real bundle predates expanded application-state closure. The built-in
application audit truthfully reports `legacy_v3_not_included`; managed
data-foundation jobs and the opportunity-evidence index are `not_present`.
Consequently this audit does not claim expanded application-state recovery,
production opportunities, Card-plane recovery, or private learner/curator
history.

Same-device APFS custody is useful local recoverability, not independent-device
disaster recovery. The recovered historical title evidence is not lexical
sense identity, translation equivalence, expression absence, conventional
usage, community authority, Card readiness, or teaching acceptance.

After every verification reader closed and before the final audit seal, the
owner validated the exact isolated target and parent, rejected symlink,
foreign-owner, resolved-path, and unexpected-member states, deleted only that
target, removed its now-empty parent, and independently observed both paths
absent. The cleanup state is
`verified_exact_path_cleanup`; the immutable backup bundle remains retained.
