# Open decisions and prototype resolutions

This register prevents convenient implementation choices from silently becoming product truth. Architecture decisions receive versioned, append-reviewed ADRs; content decisions receive scoped claims and evidence.

## Resolved for Prototype 0.1

| Decision | Resolution | Why |
| --- | --- | --- |
| Current requirements | v2.0 + v0.2 together | Each contains normative material absent from the other. |
| Card identity | Versioned pedagogical manifest, not concept node | Supersedes v0.1 and preserves independently addressable meaning objects. |
| Release corpus size | Ten candidate/inference Cards with source-registry gaps | Deep enough to cover stress cases without pretending the local documents supplied a validated corpus. |
| Next content milestone | Thirty gold Cards | Requires evidence, licensing, native/community review, and measured lessons. |
| Candidate truth | All ten start candidate/not accepted for teaching | Dictionary/institutional sources do not establish full cultural or pedagogical validity. |
| Semantic representation | Parallel stack with first-class residuals; NSM optional | Avoids one-theory capture and false equivalence. |
| JSON-LD | Interchange projection | Interoperability need does not dictate internal storage. |
| CRDT use | Only for real concurrent editing | Merge mechanics cannot settle epistemic disagreement. |
| Gesture implementation | Video-first; pose optional later | Consent, context, and interpretation matter before coordinates. |
| Private learner data | Local/private feed, export-denied by default | Raw struggle is not public knowledge. |
| Product surfaces | Local web/desktop launcher + API + JSON CLI | Satisfies user mandate and one Hapa feature spine. |
| Bulk language data | Immutable STATE_ROOT snapshots + dedicated corpus SQLite | Keeps multi-million-row source evidence outside Git, wheels, and signed learner/governance ledgers. |
| WikiDict truth | Interwiki-title seed only | A title pair is not a lexical sense/equivalence; a missing pair is not lexical absence. |
| Opportunity output | Directional, sense-anchored, candidate-only | Separate scientific confidence, pedagogical value, and human authority. |

## Architecture decisions requiring ADR evidence

| Topic | Required decision/evidence | Default guardrail |
| --- | --- | --- |
| Runtime and storage | Language/runtime, SQLite schema, migrations, projections, runtime paths | Standard-library-first; one core; data outside Git |
| Signing and identity | Transfer-verifiable algorithm, key custody/recovery, pseudonym boundary | Fail closed for public export if no verifiable signature exists |
| Hypercore | Exact feed adapter, sparse mapping, process boundary, degraded behavior | Working selective replication is a release gate; do not label NDJSON export as Hypercore replication |
| Voice | Browser/local/cloud modes, latency, consent, retention, transcript truth | Text path remains complete; no silent cloud processing |
| Media | Artifact store, consent/license model, missing-resource behavior | Cards remain intelligible without media |
| Governance | Reviewer scopes, separation of duties, appeals, reputation, moderation | No majority vote as language truth |
| Aggregate learning | Minimum cohorts, consent, withdrawal, statistical claims | No small-cohort or pedagogical superiority claim |
| Packaging | Port, launcher/service lifecycle, upgrade/rollback, platform support | Loopback only; no credential in renderer/URL/logs |

## Content decisions that remain claims

- Regional, age, register, affect, politeness, offensiveness, frequency, and naturalness labels.
- Native pronunciation, pitch/stress variation, and acceptable construction slots.
- Exact interpretations of any gesture performance.
- Whether a lesson variant improves delayed transfer for a learner background.
- Whether a contribution has community, expert, corpus, or teaching acceptance.

These decisions belong in scoped, attributed claim histories—not in hard-coded UI labels or one global status.

## Deferred beyond 0.1

- A 30-Card community-reviewed corpus and real comparative learning study.
- Pose recognition and gesture similarity search.
- Broad peer discovery, moderation, anti-abuse, and community dataset federation.
- Optional RDF/SPARQL, Graph CRDT, and DID adapters after workload evidence.
- Mobile-native packaging and quantified production SLOs.

## Activated after Prototype 0.1

The user activated corpus/dictionary ingestion, ranked expression-opportunity
discovery, and programmatic candidate-Card marking through board milestones
M7–M9. These capabilities remain local, evidence-bounded, and candidate-only;
the activation does not supply bilingual/community review or prove lexical gaps.
