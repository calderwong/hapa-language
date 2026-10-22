# Hapa Language · Meaning Cards

Hapa Language is a local-first multilingual learning world where living Cards reveal how languages and communities divide, construe, embody, and teach human meaning. The prototype keeps difference, ambiguity, provenance, learner privacy, and disagreement visible instead of routing every comparison through English.

Status: Prototype 0.1 is a verified local release across the web UI, JSON CLI,
and loopback API. All ten bundled Cards remain candidate/inference and **not
accepted for teaching** until their scoped evidence and review gaps are
resolved.

## Product surfaces

- Hapa Neoblade web UI at `http://127.0.0.1:8893`
- authenticated loopback API under `/v1`
- deterministic JSON CLI: `python3 -m hapa_language` from source or `hapa-language` when installed

All three surfaces call the same application core and use the same IDs, transitions, truth states, errors, and receipts.

The Data Foundation and Opportunity Lab are a staged, bounded M7–M9 milestone,
not part of the dated Prototype 0.1 release manifest and not a drained release.
They add local WikiDict custody and bounded
query/search mechanics for English, Italian, Japanese, Chinese, Vietnamese,
and Korean; all 30
directed opportunity routes; inspectable filtering, calibration, and learning
value; append-only private triage; and candidate-only Hapa Card proposals. The
real historical source-row corpus and a verified same-device offline restore
are local. The real title/search plane remains empty and QA-gated; independent
lexical/usage evidence, the not-yet-acquired current refresh, and independent-
device protection remain visible resource debt. Capacity is now a live,
append-only, expiring preflight rather than a permanent dated blocker.
The API, CLI (`data current status`), and Data Foundation panel now share a
pure read-only projection of existing current-refresh capacity, 24-record byte
progress, staged snapshots, lineage, and closed gate reason codes; inspection
does not initialize writable stores, measure, download, build, activate,
repair, or mutate state. Shallow snapshot inventory never becomes a current-
coverage or lifecycle-integrity claim.
Separate, protected current-refresh job surfaces now queue `plan`, `fetch`,
`build`, and deep `verify` work into a local append-only ledger, with
compare-and-set `cancel`, `resume`, and `recover` controls. HTTP only
acknowledges the durable queue entry; a leased background worker owns the long
phase, rechecks live capacity at every phase boundary, and accepts network
authority only for the exact locked Wikimedia HTTPS fetch. These jobs never
activate or roll back a snapshot. The real production closure has not been run
by the fixture-scale verification suite.
The exact six-edition Wiktionary lock now has a separate restart-safe
18-member custody plane across UI, API, and CLI: six raw dumpstatus files, six
raw SHA-1 manifests, and six XML objects. It uses non-resumable exact metadata
GETs and validator-bound resumable XML chunks, retains and byte-binds every raw
publisher artifact, quarantines permanent failures, records fresh phase
capacity, and seals under one cohort-wide lock only after 18 artifacts, six
offline relation proofs, exact managed-namespace enumeration, and a final
all-member deep revalidation. Fixture locks/receipts use a distinct synthetic
schema and root. Ordinary UI/API/CLI status reports receipt presence and
current lengths; final acquisition closure and the explicit verify worker each
return one atomic hash-bound evidence bundle from a fresh canonical deep pass.
That bundle is valid only for the canonical production lock ID/schema/digest,
`synthetic: false`, production member/relation/inventory/cohort receipt schemas,
the exact 18/6 counts and byte totals, and the matching production vault
namespace. Fixture custody is tested as fixture custody and is rejected by the
production job completion boundary.
The real 2,161,846,753-byte cohort (including 2,161,677,694 XML bytes) has not
been admitted into local production custody; the documented 169,059-byte
metadata recheck was bounded in-memory selection evidence and wrote no vault
artifact or receipt.
Source custody remains unextracted, non-queryable, unbacked-up, and ineligible
for Cards. See [Exact core-six Wiktionary acquisition](docs/WIKTIONARY_ACQUISITION.md).
See [Data Foundation and Opportunity Lab](docs/DATA_FOUNDATION.md).

The agreed hybrid boundary now has a literal-loopback Elasticsearch 8 shadow
runtime and append-only receipt status across the UI, API, and
`data hybrid status` CLI. SQLite remains the canonical corpus and active
fallback; no alias activation, Redis socket routing, or reviewed-Card delivery
is exposed. See [hybrid storage](docs/HYBRID_STORAGE.md).

The independent lexical evidence boundary pins exact Wiktionary and Tatoeba
source cohorts plus a closed Wiktextract fixture toolchain. The toolchain
includes CPython 3.12.11 arm64, pinned sources and Scribunto, a 31-wheel
offline hash lock, the exact public-domain NLTK English word list, retained
notices, and reproducible six-edition goldens. CLI and authenticated API status
are read-only. A native macOS supervisor enforces
a recursive 1 GiB process-tree RSS cap, 64 MiB aggregate-output cap, and
300-second deadline for retained fixture runs; production-scale resource proof
is not inferred from those receipts. A twice-run tiny `.xml.bz2` integration
also proves the single-controller, no-fork full-dump path. Mutable-cohort
expiry, absent publisher checksums, Mandarin scope, same-XML dependency
fixed-point closure, dated siteinfo companions, Commons sound redirects (or an
explicit governed audio exclusion), backup, streaming canonicalization, and
production-scale resource proof remain explicit blockers. See
[Independent lexical source and extractor locks](docs/INDEPENDENT_SOURCE_LOCKS.md).

**Historical integration review, 2026-10-21:** the retained Wiktextract launcher
in this isolated rehearsal is **not approved for execution or release**.
Known capability, postflight-identity and environment/receipt enforcement gaps
remain documented in that guide. The local preservation commit, fixture receipts
and inventory eligibility bits do not approve the launcher, merge this branch
into the canonical application, or qualify production extraction.

The Today screen now obtains its mission from a deterministic, non-storing
recommendation preview. Review, misconception, and evidence-gap obligations
always precede the twelve adjustable growth factors; the browser displays the
returned order and never calculates a fallback rank. See
[Deterministic recommendations](docs/RECOMMENDATIONS.md).

The conflict workbench preserves every cultural branch and exposes exact
fork/citation/presentation-merge/supersession/retraction receipts across the
web, API, and CLI. Publication visibly moves from local-private to queued and
only then to acknowledged by a verified Hypercore receipt. See
[Artifact conflicts and lineage](docs/CONFLICTS_AND_LINEAGE.md).

## Quick start

Requires Python 3.9 or newer. From a source checkout, isolate state and use one
consistent module invocation:

```sh
export HAPA_LANGUAGE_STATE_ROOT=/tmp/hapa-language-demo
python3 -m hapa_language doctor
python3 -m hapa_language init
python3 -m hapa_language launch --open
```

On macOS, `bin/Hapa Language.command` provides the same managed launch by
double-click. It opens a clean loopback URL; the first-party page creates or
resumes its short-lived same-origin session automatically, so there is no code
to copy or paste and no authority in the URL or launcher output. Inspect
or stop the exact authenticated process with `python3 -m hapa_language server status` and
`python3 -m hapa_language server stop`. An installed wheel exposes the equivalent
`hapa-language` command. See
[Packaging and lifecycle](docs/PACKAGING_AND_LIFECYCLE.md).

In a second terminal:

```sh
python3 -m hapa_language smoke
python3 -m unittest discover -s tests
```

Runtime state defaults to `~/.hapa-language` and can be isolated with `HAPA_LANGUAGE_STATE_ROOT`. It never belongs in this repository.

The browser establishes its session automatically on the same machine. The
launcher emits only the clean loopback URL and non-secret connection metadata;
the browser keeps its CSRF value in page memory and the session cookie is
HttpOnly and SameSite=Strict.

## Capability boundary

| Capability | Prototype 0.1 truth |
| --- | --- |
| Ten bundled Cards, lessons, practice, governance | Implemented with candidate/inference content; not accepted for teaching |
| Local private ledger, API, CLI, web UI | Implemented |
| Managed desktop lifecycle | Verified on macOS; other platforms bounded to Python surfaces |
| Hypercore | Optional; sidecar source ships, Node dependencies do not |
| Browser voice | Per-attempt capability only; speech processing is environment-dependent |
| Internet discovery, remote snapshot ingestion, browser peer transfer | Unavailable |

## Read first

- [Canonical product requirements](docs/PRODUCT_REQUIREMENTS.md)
- [Requirements traceability](docs/REQUIREMENTS_TRACEABILITY.md)
- [Architecture](docs/ARCHITECTURE.md)
- [Data Foundation and Opportunity Lab](docs/DATA_FOUNDATION.md)
- [Exact core-six Wiktionary acquisition](docs/WIKTIONARY_ACQUISITION.md)
- [Verified feature parity and declared surface exceptions](docs/FEATURE_PARITY.md)
- [Hapa connectivity and degraded-state contract](docs/HAPA_CONNECTIVITY.md)
- [Publication and custody boundary](docs/PUBLICATION_BOUNDARY.md)
- [Packaging, launcher, lifecycle, and rollback](docs/PACKAGING_AND_LIFECYCLE.md)
- [Threat and assumption register](docs/THREAT_AND_ASSUMPTION_REGISTER.md)
- [Private practice evidence and reversible learning credit](docs/PRACTICE_EVIDENCE.md)
- [Deterministic recommendations](docs/RECOMMENDATIONS.md)
- [Artifact conflicts and lineage](docs/CONFLICTS_AND_LINEAGE.md)
- [Documentation index](docs/README.md)
- [Release evidence and limitations](docs/RELEASE_EVIDENCE.md)
- [Current limitations](docs/LIMITATIONS.md)

## Hapa custody

- Implementation truth: this Git repository
- Product coordination: Overwatch board `hapa-app-hapa-language`
- App origin namespace: `hapa.language`
- Node identity: `hapa-language-node`
- Public shared-history custody: acknowledged origin Hypercore feeds
- Private learner custody: local non-exportable event ledger

The app never treats a signature as cultural truth, a replica merge as consensus, a model proposal as accepted teaching knowledge, or an unavailable integration as healthy.

## License

Code and redistributable original documentation are available under the MIT License. Source documents and externally linked linguistic/media materials retain their own rights; their presence or citation does not relicense them.
