# Data-foundation release verification

Status: implemented and executed  
Reviewed: 2026-07-16  
Board Cards: `hlang-data-scale-security`, `hlang-data-parity-golden`

`scripts/data_foundation_release.py` is the dependency-free release harness for
the M7–M9 data foundation. It never opens a network connection or binds a
socket. It separates two kinds of evidence that must not be conflated:

1. A read-only audit of the frozen historical WikiDict corpus at
   `/private/tmp/hapa-language-real-import-20260716`.
2. A bounded synthetic journey through the application mechanics. Synthetic
   inputs remain fixture-only, candidate-only, unreviewed, uncalibrated, and
   unpublished.

The machine-readable receipts are:

- `docs/audits/2026-07-16-data-foundation-scale-security.json`
- `docs/audits/2026-07-16-data-foundation-scale-security-post-restore.json`
- `docs/audits/2026-07-16-data-foundation-golden.json`
- `docs/audits/2026-07-16-wikidict-full-data-backup-restore.json`

Each receipt uses canonical JSON SHA-256. Dynamic acquisition timestamps,
backup UUIDs, free-space observations, and temporary paths are intentionally
excluded from the golden receipt so two identical runs produce the same
content receipt.

`release/manifest.json` remains the dated Prototype 0.1 snapshot from
2026-07-15. Its 568-test/65-Card evidence and artifact digests describe those
historical bytes; it is not a current Data Foundation release manifest and
must not be used to verify the changed documentation or node manifest. The
receipts above are a separate bounded milestone record. They do not seal the
M7–M9 release while the staged board still has blocked Cards.

That historical packet also has no authority over the current Wiktextract
executable boundary. Current launcher, fixture-boundary, and supervisor custody
is scoped separately by `release/wiktextract-boundary-manifest.json` and its
SHA-256 sidecar.

## Historical scale oracle

The deep audit opens the corpus with SQLite `mode=ro` and `query_only=ON`. It
checks terminal import and namespace-QA receipts and derives the following
physical facts from `file_imports`, `dataset_files`, `source_rows`, and the QA
receipt:

| Fact | Exact value |
| --- | ---: |
| Physical data blobs | 27 |
| Inventory rows | 37 |
| Pair TSV blobs | 20 |
| Wordlist blobs | 7 |
| Data bytes | 579,179,529 |
| Physical rows | 18,882,228 |
| Observation rows | 18,882,184 |
| Duplicate rows | 44 |
| Conflict rows | 0 |
| Placeholder anomaly rows / facts / occurrences | 740 / 850 / 1,135 |
| Literal ampersand occurrences | 43,455 |
| Rows containing U+FEFF / U+200B / U+00AD | 8 / 22 / 1 |
| Maximum raw row payload | 480 bytes |

All 740 placeholder rows are in Italian-target pair files and remain exact,
quarantined `@@@u0026` bytes. The ampersand count is ordinary literal `&`, not
an entity-decoding result. Unicode format characters remain byte-preserved.

The zero-overlap boundary between the two English wordlist shards is carried
as the already reviewed six-language-seal attestation. It is explicitly
labelled `reviewed_attestation_not_fresh_rederivation`; the normal release run
does not hide the expensive cross-shard join behind a fast command. A fast
oracle run also labels deep marker values
`not_rederived_in_fast_mode_expected_oracle_only` instead of claiming they were
freshly counted.

These facts prove physical custody, parsing, byte preservation, and quarantine
behavior. They do not establish lexical senses, translation equivalence,
lexical absence, cultural truth, or Card readiness.

## Golden journey

The golden run creates an isolated state and executes this order:

1. Validate the canonical WikiDict catalog and its 20-of-30 frozen legacy
   direction topology.
2. Build two deterministic local Git fixture repositories with LICENSE,
   README, one pair TSV, and one wordlist.
3. Move fixture `HEAD` after sealing the manifest, interrupt acquisition after
   two objects, resume it, and verify the acquired snapshot offline. The pinned
   manifest commit—not moving `HEAD`—is used.
4. Strictly import exact UTF-8 rows containing a duplicate, placeholder,
   literal ampersand, U+FEFF, U+200B, and U+00AD; run namespace QA.
5. Query two cursor pages and issue eight reads through four worker threads.
6. Ingest one unmistakably synthetic lexical-sense fixture per core language.
   The ensemble covers all 30 directions. These 30 candidates exercise
   mechanics only, all 30 pass through the artifact filter and realization
   classifier, and all are permanently ineligible for opportunity promotion.
7. Evaluate the production evidence catalog separately. All 30 directions
   truthfully route to `resource_gap`, with zero production candidates.
8. Classify one synthetic candidate, score and rank it with
   `pair_uncalibrated`, store its complete recomputable score receipt in the
   corpus schema-v4 evidence column, project triage, and record an append-only
   `needs_evidence` action in the local-private/export-never registry.
9. Run the Card marker and forge. Calibration, review, evidence, and content
   gates block the result. No authoritative Card is created.
10. Create and fully verify a full-data v3 byte-copy backup, mutate a copied
    member and verify tamper rejection, delete the isolated live state, restore
    offline, re-audit corpus integrity, and requery both rows and the
    candidate-only opportunity, the complete schema-v4 score receipt, and the
    managed opportunity-evidence index.

The run is deterministic and destructive only inside its temporary fixture
root. It neither touches the real historical corpus nor the separately managed
real backup destination.

## Engineering and adversarial matrix

Every matrix row records its executed observation and claim boundary. A row is
never reported as passed merely because code exists.

Executed pass rows cover bounded streaming import, concurrent readers,
cursor advancement, cancel/restart, backup/delete/restore, traversal rejection,
symlink rejection, malformed TSV rollback, Unicode byte preservation,
caller-supplied URL rejection before network, moving-ref pinning, backup member
tamper detection, and the 1 MiB parser row ceiling.

`archive` and `decompression-bomb` are
`not_applicable_by_design`: the tested acquisition boundary accepts pinned Git
objects and exposes no archive extractor. This truth label says that zero bytes
were decompressed; it is not a claim about the safety of an unimplemented
decompressor.

The public golden receipt is scanned for an exact private canary that was
written only into the local-private triage event. Package-controlled runtime
sources under `hapa_language`, `web`, `data`, and `schemas` are scanned for
high-confidence PEM, OpenAI-key, and AWS-key forms. This is a narrow release
gate, not a general-purpose secret detector.

## Real-backup boundary

The original scale receipt is preserved as historical evidence from the run
before the real destination existed. The post-restore scale receipt reads the
now-present bundle's control manifest and verifies `manifest.sha256` without
modifying the bundle. That probe is labelled
`manifest_digest_verified_read_only`; it remains control-only and is not
silently upgraded into fresh full-member proof.

The harness selects the baseline filename while the real backup is unavailable
and the distinct `-post-restore` filename after its control manifest verifies.
Both JSON/Markdown pairs are write-once: exact reruns are idempotent, while any
different bytes at an existing dated path fail with
`evidence_path_already_sealed` and require a distinct `--output-root`.

The separate real backup/restore audit records the stronger operation: full
verification as the restore precondition, exact staged and installed closure,
offline isolated install, and a separate deep read-only corpus requery with
zero historical-oracle mismatches. It also records exact-path cleanup after all
verification readers closed and before the final audit seal while retaining the
backup bundle. This is the valid
legacy-v3 shape without expanded application-state closure or current snapshot
bytes. If the configured destination is absent in a future run, the harness
still emits the typed blocker `real_full_data_backup_unavailable`.

A same-device APFS clone or byte copy is not device-loss protection. Only a
separately observed and operator-attested independent device can close that
protection claim.

## Commands

Run the complete evidence pass:

```sh
python3 scripts/data_foundation_release.py --mode all
```

Run only the deterministic golden fixture:

```sh
python3 scripts/data_foundation_release.py --mode golden
```

Run the scale/security receipt without the large fresh byte-marker scan:

```sh
python3 scripts/data_foundation_release.py \
  --mode scale-security \
  --fast-oracle \
  --output-root /private/tmp/hapa-language-data-foundation-fast-audit
```

Run the focused regression suite:

```sh
PYTHONPYCACHEPREFIX=/tmp/hapa-language-pyc \
python3 -W error::ResourceWarning -m unittest \
  tests.test_data_foundation_release
```

The fast mode is for mechanics and receipt wiring. The committed scale audit
must be generated with the default deep scan before its exact marker counts are
claimed as freshly rederived.
