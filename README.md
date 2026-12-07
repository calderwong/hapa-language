# Hapa Language · Meaning Cards

[Public demo](https://calderwong.github.io/hapa-prototype-demos/language/?v=464cc5c) · Original front end in offline mode; no live data.

<!-- HAPA_ECOSYSTEM_CONTEXT_START -->
## Hapa ecosystem context

Unless this repository explicitly declares a narrower, evidence-backed maturity for a particular capability, treat its Hapa-facing work as **First Pass / Prototype Stage**. Interfaces and workflows may change. There is no general promise of stability, compatibility, uptime, production support, or fitness for a particular use. A label such as **Core** describes current ecosystem importance, not production readiness; a declared release, verified state, MVP, scaffold, or archive status applies only to the named surface and supporting evidence.

Use Hapa as an artist kit. Apps and nodes are work surfaces or specialized paints; Cards and Decks are reusable swatches, recipes, constraints, and remembered techniques; agents are paintbrushes that apply and combine them; Hapa protocols keep the canvas attributable, bounded, and reversible. Start from the closest existing app, Card, agent pattern, or protocol as a **jump-off point**, adapt that pre-existing wisdom to the new problem, verify the result, and preserve source ownership, custody, licenses, attribution, and lineage.

Calder welcomes **for-profit and nonprofit teams and organizations** to suggest a clearly attributed ecosystem presence, service integration, public-interest pilot, connector, Card/Deck, agent route, or future decentralized-commerce experiment. This is an open invitation to explore, not a promise of partnership, acceptance, compatibility, decentralization, funding, commerce capability, or commercial outcome. Canonical guidance: `$HAPA_FRONT_DOOR_ROOT/docs/ECOSYSTEM_STAGE_AND_PARTICIPATION.md` ([public copy](https://github.com/calderwong/hapa/blob/main/docs/ECOSYSTEM_STAGE_AND_PARTICIPATION.md)).
<!-- HAPA_ECOSYSTEM_CONTEXT_END -->

Hapa Language is a local-first multilingual learning world where living Cards reveal how languages and communities divide, construe, embody, and teach human meaning. The prototype keeps difference, ambiguity, provenance, learner privacy, and disagreement visible instead of routing every comparison through English.

Status: Prototype 0.1 is a verified local release across the web UI, JSON CLI,
and loopback API. All ten bundled Cards remain candidate/inference and **not
accepted for teaching** until their scoped evidence and review gaps are
resolved.

## Product surfaces

First-release work now includes a [two-pilot editorial review edition](docs/FIRST_LANGUAGE_CARDS_REVIEW.md)
at `/review-edition`: Casino (Italian/English) and 恋の予感 (Japanese/English).
These are source-linked lesson drafts for feedback, not forged or accepted teaching Cards.

A [broad discovery pool](docs/BROAD_TARGET_DISCOVERY.md) at `/discovery` mines
multilingual dictionary headwords and IPA for spelling collisions and sound-alike
leads. It is separate from the Card catalog: candidates are not confirmed false
friends or accepted lessons. The local dataset is optional and lives outside Git.

- Hapa Neoblade web UI at `http://127.0.0.1:8893`
- authenticated loopback API under `/v1`
- deterministic JSON CLI: `python3 -m hapa_language` from source or `hapa-language` when installed

All three surfaces call the same application core and use the same IDs, transitions, truth states, errors, and receipts.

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

- [First Language Cards: false friends, expression contrasts, ranking, skills, translation, and execution plan](docs/FIRST_LANGUAGE_CARDS_PLAN.md)
- [Canonical product requirements](docs/PRODUCT_REQUIREMENTS.md)
- [Requirements traceability](docs/REQUIREMENTS_TRACEABILITY.md)
- [Architecture](docs/ARCHITECTURE.md)
- [Verified feature parity and declared surface exceptions](docs/FEATURE_PARITY.md)
- [Hapa connectivity and degraded-state contract](docs/HAPA_CONNECTIVITY.md)
- [Evidence-to-Lesson Card, stack integration, and documentation continuity](docs/HAPA_CONNECTIVITY.md#incremental-evidence-to-lesson-card-contract)
- [Sanitized Second Brain writeback and retrieval contract](docs/SECOND_BRAIN_WRITEBACK.md)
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
