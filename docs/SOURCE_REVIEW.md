# Hapa Language source review

Status: verified local source audit  
Reviewed: 2026-07-14  
Repository root: `/Users/calderwong/Desktop/hapa-language`  
Protocol reviewed: `/Users/calderwong/Desktop/hapa/docs/HAPA_PROTOCOL_STANDARDS.md`

## Scope

Every content file that existed in the source folder before implementation was inspected. Rich text was converted to plain text with macOS `textutil` for read-only analysis; the originals remain untouched and committed in Git. The pre-existing `.DS_Store` filesystem metadata was preserved but intentionally excluded from the content inventory.

| Source | SHA-256 | Disposition |
| --- | --- | --- |
| `hapa-language-learning-reqs.rtf` | `a447c2a0abda1ec0c9abff6f2a5fd1de7a67aebaa63f38dd3dd39c13fa93e7c7` | Primary contract. Contains Consolidated Requirements v2.0 followed by the complementary v0.2 requirements. |
| `hapa-language-learning-context.rtfd/TXT.rtf` | `509cef992112c193e681903becd3d0b5259c9de25921359a953b687588898929` | Conversation history, older v0.1 requirements, and a substantial repeat of the primary contract. Useful for intent; not authoritative where superseded. |
| `hapa-language-learning-context.rtfd/Attachment.png` | `6669719033ae6d8a9388ce58785e3cefa6a374816db9a35726cde0e4c9b9f8a1` | A generic broken-attachment/question-mark placeholder. It contributes no visual requirement. |
| `hapa-languae-research-pass-0.01.rtfd/TXT.rtf` | `0426d023c50e95c9ae73eb25883e9771a6131fdb4c06c386d4bd66764f739aa3` | Exploratory research memo. It supplies hypotheses and citations, not settled architecture or canon. |
| `hapa-languae-research-pass-0.01.rtfd/unknown.svg` | `5c56b458fe86e5c70047b9f8759ee7c5c8550e1f8eceef5326065026c10d53c4` | Left equation bracket glyph. No independent requirement. |
| `hapa-languae-research-pass-0.01.rtfd/1__#$!@%!#__unknown.svg` | `db11fa2b7baf4d967dce171f80bc0f8a8df132709fb2085da32e4d252c3104f2` | Right equation bracket glyph. No independent requirement. |

The primary file contains 141 coded requirements: 59 in v2.0 and 82 in v0.2. The context file contains 46 older v0.1 requirements before repeating much of the consolidated work.

## Source precedence

1. Consolidated Requirements v2.0 and v0.2 are one current contract. Their numbering is not a recency signal; each covers material the other omits.
2. v0.1 is intent history. Its statement that one Card is one concept is superseded.
3. The research pass is a proposal source. The consolidated requirements explicitly accept, adapt, reject, or defer its claims.
4. Hapa Protocol Standards add repository, feature-spine, UI/API/CLI, auth, documentation, accessibility, packaging, and truth-safety gates required by the user and ecosystem.
5. The Overwatch board owns coordination truth. This repository owns implementation and content custody.

## Decisive reconciliation

The current invariant is:

> A Card is a portable, versioned pedagogical manifest over independently addressable meaning-graph objects.

Concepts, senses, forms, constructions, frames, construals, claims, evidence, lessons, gestures, learner events, and contributions remain distinct. A Card may assemble them without becoming their identity or copying their authority.

The following research proposals are not product invariants:

- Natural Semantic Metalanguage as the only universal representation;
- Locorda or NextGraph as the mandatory RDF/CRDT substrate;
- `did:crdt` as the required identity stack;
- a fixed open-slot/fixed-slot weight or universal longest-match parser;
- mandatory pose extraction before a consented video workflow exists;
- illustrative hand movements treated as conventional community gestures;
- an infrastructure-first roadmap.

JSON-LD is an interchange projection. CRDTs are selected only for genuine concurrent editing. Hypercore remains the required shared-history source unless an ADR records and proves a replacement. An unavailable/degraded adapter is a truthful runtime state, not a substitute for the Prototype 0.1 replication gate.

## Product conclusions

- Hapa Language is meaning-graph-first, concept-centered, non-pivot, local-first, and peer-oriented.
- Language alignment preserves overlap, divergence, framing, uncertainty, and residual meaning.
- Knowledge is carried by scoped, attributable claims. Data convergence is not cultural consensus.
- Cards teach in three to ten minutes through elicitation, contrast, production, teach-back, contribution, and delayed review.
- Linguistic-form errors and conceptual-transfer errors are different evidence.
- Raw learner attempts, recordings, and transcripts remain private by default.
- Contributions are proposal-only until the appropriate scoped review accepts them.
- Signed languages are languages; gesture, prosody, gaze, and posture are contextual multimodal objects.
- The defining proof is one complete Card loop, followed by a ten-Card semantic stress slice.

## Evidence limitations

The source documents summarize research but do not provide a complete redistributable bibliography or licensed media set. Dictionary attestation is not community validation, corpus frequency, regional consensus, or proof that a lesson works. All prototype content therefore starts `candidate` and `not_accepted_for_teaching`.

The initial Card quantity conflicts across roadmap passages: one begins with ten audited prototypes; another proposes 30–50. Prototype 0.1 uses ten product-selected candidate/inference Cards, each subject to a source-registry gap audit, as its complete engineering and learning-loop gate. Thirty community-reviewed gold Cards is the next content milestone, not a hidden claim about the first release.

## WikiDict data-foundation addendum

The M7–M9 data-foundation quest adds WikiDict only as an immutable local seed.
The pinned repositories contain Wikipedia/Wikidata interwiki title pairs and
monolingual title lists, not dictionary senses, definitions, part of speech,
examples, pronunciation, frequency, or proof of translation equivalence.
Italian and Chinese use declared Calder forks; English and Japanese use pinned
upstream repositories. Vietnamese and Korean have wordlists and source-side
pairs but no target repositories, so missing directions are source coverage
gaps.

Legacy files also contain non-main namespaces, corrupt placeholder rows,
reverse-pair disagreements, split wordlist artifacts, and physical row counts
that differ from README statistics. Raw bytes remain immutable; import QA must
report physical, namespace-zero, quarantined, and unknown-namespace counts
separately. No title-row absence can become a lexical-gap, inexpressibility,
community-acceptance, or pedagogical claim. Lexical hypotheses require separate
licensed sense and usage evidence plus review.
