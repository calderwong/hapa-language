# C01 golden fixture contract

Status: deterministic engineering oracle for the first-Card flow

The golden set proves that one bounded C01 story has the same application
result through the shared core, protected loopback API, JSON CLI, and the exact
Card-detail payload composition consumed by the browser. It does not prove that
C01 is accepted teaching knowledge, that either candidate analysis is socially
authoritative, or that the synthetic practice record demonstrates learning.

## Fixture set

The committed set is `tests/fixtures/golden/`:

- `c01_story.json` defines the fixed commands, semantic assertions, exact
  normalization rules, and SHA-256 oracles.
- `tamper_cases.json` defines eight mutation recipes. The recipes contain no
  injected learner content, credential, recording, or media bytes; tests create
  their harmless prohibited markers only in memory.
- `manifest.json` declares every payload file with its exact byte SHA-256,
  schema, purpose, provenance, license scope, privacy class, and truth status.

A manifest cannot contain the SHA-256 of its own final bytes without an
impossible self-reference. The exact manifest bytes are therefore anchored by
`MANIFEST_SHA256` in `tests/test_golden_fixtures.py`; the manifest itself
declares and hashes every other file in its authority. The audit also rejects
an undeclared file, missing declared file, duplicate JSON member, noncanonical
encoding, metadata gap, or digest drift.

All fixture JSON uses UTF-8 Hapa canonical JSON plus one final LF. SHA-256
oracles hash canonical JSON without the final file newline when they describe
a runtime payload, and exact bytes when they describe a committed file. The two
scopes are named separately in the tests.

## Complete story

The trace contains 15 results in a fixed order:

1. protected C01 Card detail;
2. protected C01 graph and claim set;
3. lesson start;
4. nine ordered scene-first lesson steps;
5. lesson completion;
6. one schema-valid coded practice record; and
7. the final resume/read projection.

The synthetic actor is always
`learner:fixture-only-c01-golden`. It exists only inside isolated temporary
state and is not a person, account, example learner, or reusable identity. The
attempt records only cue code, response mode/presence, intervention code, and
the explicitly partial outcome. It makes no pedagogical-success claim and
contains no response text, transcript, recording, hesitation,
biometric value, private note, or source example. Its custody remains
`private_learner_non_exportable`, its export class is `never`, and its result is
`private_observation_not_pedagogical_proof`.

The story preserves both committed C01 candidate claims and asserts neither as
accepted for teaching. Their separate claim identities, objects, evidence,
scope, uncertainty, and candidate facets remain intact. “Competing” here means
the Card’s existing truth reason and coexisting analyses are preserved without
settlement; the fixture does not invent a winner or add a validation facet.

## Missing media and offline truth

C01 remains a partial candidate with `media: unavailable` and an explicit
`licensed_audio_video` gap. No audio, image, video, data URI, content blob, or
artifact byte is present in this fixture set. Source metadata and independently
worded prototype content retain the rights boundaries already declared by the
source registry; the fixture structure and synthetic commands are MIT-licensed.

The lesson proves a text/keyboard/nonverbal path with no required network,
camera, microphone, or English pivot. The browser static contract must retain
its text-only degraded scene and offline listener. An explicitly disabled peer
runtime must say `unavailable` and `acknowledged: false`; offline capability is
not relabelled as peer replication.

## Surface equality

Each adapter runs the same commands against a fresh isolated state directory:

- the core calls `HapaLanguageService` directly;
- the API requires bearer authority and separately proves an unauthenticated
  Card read returns 401;
- the CLI emits one JSON object and one newline for every operation; and
- the browser projection composes the same `/v1/cards/C01` and `/v1/graph/C01`
  objects used by the current static client, including resolved/partial flags.

The full traces are compared as canonical JSON. Normalization never deletes a
field recursively. It replaces values only at these asserted path patterns:

- `$[*].result.receipt.digest`;
- `$[*].result.lesson.started_at`;
- `$[*].result.lesson.last_step_at`;
- `$[*].result.lesson.stage_trace[*].observed_at`;
- `$[*].result.lesson.completed_at`;
- `$[*].result.lesson.review_due_at`;
- `$[*].result.lesson.delayed_review.due_at`;
- `$[*].result.practice.observed_at`; and
- `$[*].result.practice.recorded_at`.

Every timestamp must be an RFC3339 UTC value and every normalized receipt
digest must be lowercase SHA-256. Every rule must match at least once, and an
uncovered RFC3339 timestamp fails the test. Event IDs, lesson/practice IDs,
operations, object versions, coded evidence, truth states, and all other
receipt fields stay exact. This makes an adapter divergence fail even when its
JSON is otherwise valid.

## Tamper and self-audit matrix

| Mutation | Required failure |
| --- | --- |
| Change API Card identity | cross-surface divergence |
| Substitute the Card oracle digest | payload digest mismatch |
| Add a raw learner field | private-field denial |
| Add a media-byte field | media-byte denial |
| Append one byte to a declared payload | manifest digest mismatch |
| Replace canonical bytes with pretty JSON | canonical-encoding denial |
| Inject a credential-shaped value in memory | secret-value denial |
| Remove a payload license declaration | manifest metadata denial |

The recursive audit also denies credential-like values, private keys, bearer
tokens, canaries, unapproved learner identifiers, raw learner field names, and
media-byte containers. Explicit privacy/truth metadata such as
`privacy_class`, `export_class`, and `truth_status` remains allowed because it
describes the boundary rather than carrying private content.

## Deliberate update procedure

Run:

```text
python3 -m unittest tests.test_golden_fixtures -v
```

If a deliberate core or C01 contract change moves an oracle, first inspect the
actual normalized trace divergence and confirm privacy, rights, truth, and
surface parity. Then update the story oracle, canonical payload bytes, payload
SHA in the manifest, and final manifest anchor together. Never refresh a digest
merely to make the test pass, and never paste source examples or real learner
data into a fixture.
