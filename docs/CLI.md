# JSON CLI

Status: implemented prototype adapter
Contract: `hapa.language.operation-result.v1`
Reviewed: 2026-07-17

The `hapa-language` command is the automation and operator surface for the same
application core used by the web UI and loopback API. It does not contain a
second set of learning transitions. Successful commands write exactly one JSON
value to standard output; failures write exactly one JSON error value to
standard error and never print a traceback.

Use either the installed entry point or the module form:

```sh
hapa-language status
python3 -m hapa_language status
```

Global options precede the command:

```sh
python3 -m hapa_language \
  --state-root /tmp/hapa-language-demo \
  --pretty \
  cards
```

Mutable state defaults to `~/.hapa-language`. `--state-root PATH` isolates it;
`--data-root PATH` selects a different committed content corpus. Never put the
state root or its bearer/session authority into Git.

## Result and error contract

Every completed command returns an object containing `ok`. Service results keep
their native stable fields and truth labels. Errors have this shape:

```json
{"ok":false,"error":{"code":"card_not_found","message":"Card was not found","status":404}}
```

Exit status `0` means the command's `ok` value is true. Exit status `1` means a
valid command could not complete. Exit status `2` means command-line, JSON, or
input parsing failed. Invalid syntax also produces a JSON error,
while `--help` remains conventional terminal help.

Expected service, storage, and backup failures map to stable error codes.
Unexpected adapter exceptions are reduced to the fixed message `command could
not be completed`; exception text, filesystem paths, and tracebacks are never
returned.

Input JSON rejects duplicate keys, non-finite numbers, and non-object roots.
Commands accepting a body support exactly one of:

- `--json '{...}'`;
- `--input bundle.json`;
- `--input -` to read standard input.

Explicit command flags override same-named fields in the supplied JSON object.

## Read commands

```sh
hapa-language health
hapa-language status
hapa-language readiness
hapa-language capabilities
hapa-language routes
hapa-language cards
hapa-language card C01
hapa-language graph C01
hapa-language sources
hapa-language profile --learner-id learner:local
hapa-language progress --learner-id learner:local
hapa-language reviews --learner-id learner:local
hapa-language contributions
hapa-language governance cases
hapa-language events verify
```

`health` is deliberately constant and non-diagnostic. `status`, `readiness`,
and `doctor` expose local operational detail. All ten bundled Cards remain
`candidate_not_accepted_for_teaching`; reading or signing them does not promote
their epistemic state.

## Local data foundation and opportunity lab

The `data` and `opportunities` families call the same service methods as the
loopback API. Reads are bounded and offline; no command accepts a URL, raw
upload, or arbitrary backup path.

```sh
hapa-language --state-root ~/.hapa-language data status
hapa-language --state-root ~/.hapa-language data hybrid status
hapa-language --state-root ~/.hapa-language data current status
hapa-language data source-locks status
hapa-language --state-root ~/.hapa-language data current jobs --limit 25
hapa-language --state-root ~/.hapa-language data current show \
  'current-refresh-job:sha256:…'
hapa-language --state-root ~/.hapa-language data current plan --dry-run
hapa-language --state-root ~/.hapa-language data current fetch \
  --network-authority allow_exact_wikimedia_https \
  --idempotency-key current-fetch-20260716-001
hapa-language --state-root ~/.hapa-language data current worker --once
hapa-language --state-root ~/.hapa-language data wiktionary status
hapa-language --state-root ~/.hapa-language data wiktionary jobs --limit 25
hapa-language --state-root ~/.hapa-language data wiktionary plan --dry-run
hapa-language --state-root ~/.hapa-language data wiktionary acquire \
  --network-authority allow_exact_locked_wikimedia_https \
  --idempotency-key wiktionary-acquire-20260701-001
hapa-language --state-root ~/.hapa-language data wiktionary worker --once
hapa-language --state-root ~/.hapa-language data catalog
hapa-language --state-root ~/.hapa-language data jobs --limit 25
hapa-language --state-root ~/.hapa-language data search casa \
  --language it --target-language en --match prefix --limit 25

hapa-language --state-root ~/.hapa-language opportunities list \
  --source-language it --target-language en --limit 25
hapa-language --state-root ~/.hapa-language opportunities show 'opportunity:…'
hapa-language --state-root ~/.hapa-language opportunities discover \
  --limit 50 --dry-run
hapa-language --state-root ~/.hapa-language opportunities discover \
  --limit 50 --idempotency-key discovery-20260716-001
hapa-language --state-root ~/.hapa-language opportunities rank \
  --input ./score-inputs.json --limit 100
hapa-language --state-root ~/.hapa-language opportunities rank \
  --input ./score-inputs.json --limit 100 --store
```

`data status` performs a fresh, network-free capacity preflight and appends its
content-addressed receipt. Its JSON separates volume total, immediately free,
optional macOS important-usage/reclaimable capacity, build peak, untouched
reserve, measurement time, and five-minute expiry. An unavailable optional
provider is explicit and uses the conservative immediately-free fallback. The
command does not download, import, activate, back up, or delete anything.

`data hybrid status` dispatches before writable application stores are
initialized. It reads only verified append-only Elasticsearch shadow receipts,
uses no network, creates no state root, and performs no alias activation. It
also reports the fixed authority boundary: canonical SQLite, disposable Redis,
and reviewed-Card-only Overwind. `not_built` means no verified runtime receipt
exists; it is not inferred service failure or permission to route reads.

`data current status` calls the pure read-only current-refresh projection. It
does **not** perform that fresh measurement or append a capacity receipt. It
inspects only existing immutable capacity, acquisition, staged-snapshot, and
lineage evidence; returns exact 24-record and byte progress plus closed gate
reason codes; uses no network; and exposes no acquisition, build, activation,
rollback, or repair side effect. Repeating it against unchanged bytes leaves the
state tree unchanged; this command dispatches directly to the projection and
does not initialize the writable application stores. Acquisition objects receive a deep local digest recheck;
the staged SQLite inventory is deliberately limited to its receipt, content
address, and byte size and reports that limitation in JSON. Consequently,
snapshot-integrity-dependent gates remain blocked until a dedicated deep
verification action supplies that proof.

`data source-locks status` is a separate pure metadata projection. It validates
the exact committed Wiktionary, Tatoeba, and Wiktextract locks and evaluates
the Tatoeba cohort expiry at read time. It dispatches before writable
application stores are initialized, creates no state root, uses no network,
and exposes no source-acquisition, Human-authority, relock, or extraction
action. A stale or drifted mutable cohort fails closed; an intact cohort still
reports the checksum and Mandarin-scope Human gates and remains acquisition
ineligible. The Wiktextract projection distinguishes its verified offline
six-edition fixture boundary from production execution, which stays blocked on
rights, dump dependency closure, backup, and scale evidence. The fixture
projection reports the recursive RSS supervisor and exact 1 GiB cap without
turning that bounded page-fixture observation into a full-dump claim. See
[independent source locks](INDEPENDENT_SOURCE_LOCKS.md).

The other `data current` commands are a deliberately separate durable-job
surface:

```sh
hapa-language data current plan \
  --idempotency-key current-plan-001
hapa-language data current build \
  --idempotency-key current-build-001
hapa-language data current verify \
  --idempotency-key current-verify-001
hapa-language data current cancel 'current-refresh-job:sha256:…' \
  --expected-state partial --expected-version 12 --dry-run
hapa-language data current cancel 'current-refresh-job:sha256:…' \
  --expected-state partial --expected-version 12 \
  --idempotency-key current-cancel-001
hapa-language data current resume 'current-refresh-job:sha256:…' \
  --expected-state cancelled --expected-version 13 \
  --idempotency-key current-resume-001
hapa-language data current recover 'current-refresh-job:sha256:…' \
  --expected-state interrupted --expected-version 14 \
  --idempotency-key current-recover-001
```

`plan`, `fetch`, `build`, and `verify` accept `--json` or `--input` as well as
flags. All four support `--dry-run`; cancel/resume/recover do too. Stored
commands require an idempotency key. New jobs require expected state `absent`
and version `0`; actions require the state and version returned by the most
recent read. Fetch is the only operation that accepts explicit
`allow_exact_wikimedia_https` authority, and it still uses only the locked
Wikimedia URLs and digests.

The direct CLI queues a job but does not create a detached daemon. A running
`hapa-language serve` process resumes an existing ledger and owns the leased
background worker. Without the service, run `data current worker --once`
repeatedly: one invocation processes one bounded fetch chunk or one complete
plan/build/verify phase. Jobs are append-only and restart-safe, with visible
`requested`, `queued`, `running`, `partial`, `cancelling`, `cancelled`,
`blocked`, `failed`, `interrupted`, `recovered`, and `complete` states. Build
cancellation is applied at the next safe phase boundary; no command activates
or rolls back a snapshot.

`data wiktionary` is a distinct exact-lock byte-custody surface. `status` is
read-only and network-free. It reports receipt presence and current lengths,
not a fresh content hash: `verified_members`, `verified_relations`, and
`cohort_sealed` remain conservative in that projection. Final `acquire`
closure and explicit `verify` completion instead return a hash-bound
`deep_verification` object with the 18/6 counts, cohort/inventory/relation
receipt digests, current-byte/semantic checks, publication revalidation, and
its own evidence digest. It additionally binds the canonical production lock
ID/schema/digest, `synthetic: false`, the four production receipt schemas, the
exact production byte totals, and the production vault identity. A fixture or
tampered identity fails instead of completing; an invalid public bundle is
atomically downgraded without deep truth, verified counts, or custody digests.
`plan`, `acquire`, and `verify` queue the durable
job of the same name; `jobs`, `show`, `cancel`, `resume`, `recover`, and
`worker --once` share the current-job state/version and idempotency mechanics.
Only `acquire` accepts
`--network-authority allow_exact_locked_wikimedia_https`. There is no CLI flag
for a URL, mirror, `latest` alias, filename, checksum, destination, or chunk
size. A successfully sealed acquisition proves only a 2,161,846,753-byte
18-member source cohort plus six offline publisher relation proofs at its
cohort-wide final deep barrier. A later `verify` run recomputes current
integrity; ordinary status does not extend the earlier proof through time.
Neither result performs extraction, makes bytes queryable, verifies a backup,
promotes content, creates Cards, or establishes teaching truth. See
[exact core-six Wiktionary acquisition](WIKTIONARY_ACQUISITION.md).

Search and list cursors are opaque and bound to the exact query/filter set.
Limits are 1–100 (discovery source-sense limit: 1–50; rank input maximum: 500).
Current production discovery truthfully returns 30 `resource_gap` directions
and no expression candidate until independent lexical-sense and usage sources
are acquired and pinned. WikiDict title links alone are not lexical equivalence
or evidence that an expression is absent.

Ranking is a dry run by default. `--store` immutably preserves every complete
validated score receipt and selects it as current through the corpus
compare-and-set rule; compact mark/draft commands never promote a list-summary
score.

Private triage is compare-and-set and append-only:

```sh
hapa-language --state-root ~/.hapa-language opportunities triage 'opportunity:…' \
  --expected-version 0 \
  --occurred-at 2026-07-16T12:00:00Z \
  --actor-id curator:local \
  --action needs_evidence \
  --reason-code reason:independent-usage-required \
  --idempotency-key triage-001
```

Use `--dry-run` to validate the exact action without appending. Decisions stay
`local_private` and `export_class: never`. `mark` and `draft` accept either an
exact packet with `--json`, `--input`, or the `--value-score`,
`--triage-action`, and `--content` JSON flags, or the same compact contract as
the local Opportunity Lab:

```sh
hapa-language --state-root ~/.hapa-language opportunities mark 'opportunity:…' \
  --actor-id curator:local --expected-version 0 \
  --reason-code reason:card-ready \
  --evidence-id evidence:lexical:… --evidence-id evidence:usage:… \
  --idempotency-key mark-001

hapa-language --state-root ~/.hapa-language opportunities draft 'opportunity:…' \
  --marker-receipt-id 'urn:hapa:language:card-opportunity-marker:sha256:…' \
  --content-inputs '{}' --idempotency-key draft-001
```

Compact commands resolve the stored full current score and stored candidate
content; they never derive a full score from list fields. A content refinement
that changes the exact marker basis must be marked again. Both forms can record
only candidate marker/proposal receipts: they never publish, accept teaching
knowledge, or create an authoritative Card.

Full-data backup is identifier-based and service-routed:

```sh
hapa-language --state-root ~/.hapa-language data full-backup create \
  --backup-id snapshot-20260716 --dry-run
hapa-language --state-root ~/.hapa-language data full-backup create \
  --backup-id snapshot-20260716 \
  --storage-intent same_device --copy-strategy apfs_clone --source-offline \
  --idempotency-key full-backup-20260716
hapa-language --state-root ~/.hapa-language data full-backup verify \
  --backup-id snapshot-20260716
```

The CLI chooses no destination path: the service derives it from the state
root and backup ID. `--source-offline` is required for an APFS corpus clone.
Same-device copies remain useful exact recovery bundles but are explicitly not
device-loss protection. The service applies the closed 256 GiB logical-size
ceiling and 64 GiB untouched reserve automatically; neither is inferred from
the other, and no hidden CLI size override is required. Dry-run output exposes
that policy but does not claim a live free-space measurement. Destructive
restore stays outside the live CLI/API adapter and requires the documented
offline restore workflow.

## Universal Card-plane review gate and offline handoff

The five Card-plane commands call the same service methods as the API and
browser. None contains a subprocess, Anvil-store, or live Overwind-delivery
action. The eligibility command also loads no token and opens no outbox.

```sh
hapa-language card-plane status
hapa-language card-plane delivery-eligibility
hapa-language card-plane export
hapa-language card-plane export --output ./hapa-language-card-plane.json
hapa-language card-plane stage --dry-run
hapa-language card-plane stage --idempotency-key card-plane-stage-001
hapa-language card-plane acknowledge \
  --input ./receipt-wrapper.json \
  --idempotency-key card-plane-ack-001
hapa-language card-plane acknowledge --input ./receipt-wrapper.json --dry-run
```

Status, delivery eligibility, export, and stage dry-run create no Card-plane
directory or database. Current eligibility is deterministically blocked because
all ten Cards remain candidate/inference content requiring explicit review.
A real stage creates or reuses immutable events in the dedicated local spool
and remains `local_unacknowledged`; it never sends or syncs. `--output` is
create-only and atomically writes just the deterministic offline package.

`receipt-wrapper.json` must contain exactly `{"receipt": <one Overwind ingress
result>}`. Only the exact `accepted` or compact `idempotent_duplicate` shape,
with JSON `durable: true`, Postgres backend, and every outcome-specific binding,
can acknowledge as an operator-attested import. The CLI does not authenticate
the producer or independently prove a Postgres commit; a same-account process
can fabricate otherwise valid bytes. Rejections are quarantined. The required inner envelope
`timestamps.acknowledged_at` is origin-normalization metadata, not receipt
truth. Acknowledgement `--dry-run` validates against staged history without
importing or quarantining. See [CARD_PLANE.md](CARD_PLANE.md).

## Deterministic recommendation preview

The policy disclosure and non-storing Today preview are available without an
idempotency key:

```sh
hapa-language recommendation policy

hapa-language recommendation preview \
  --learner-id learner:local \
  --as-of 2026-07-15T12:00:00Z \
  --limit 3 \
  --weight compositional_leverage=2 \
  --dry-run
```

`--weight FACTOR=VALUE` may be repeated. Values are from 0 through 2, `limit`
is 1 through 10, `as_of` is required canonical UTC, and `--dry-run` must remain
true. The exact request can instead be supplied with `--json` or `--input` using
schema `hapa.language.recommendation-request.v1`.

The returned order is the service order: due review, coded misconception, and
supported evidence-gap obligations precede the twelve weighted growth factors.
The result includes factor/obligation traces and policy, learner-snapshot, and
projection digests, while leaving both private and public history unchanged.
Unknown evidence is neutral/full-uncertainty, all exact supported known-language
matches remain plural bridge context, and lesson selection is display-only.
See [RECOMMENDATIONS.md](RECOMMENDATIONS.md).

## Profile onboarding and consent

Onboarding is a private, idempotent profile transition on the shared service:

```sh
hapa-language profile onboard \
  --known-language 日本語 \
  --known-language Italiano \
  --goal conversation \
  --goal notice_meaning_differences \
  --privacy-acknowledged \
  --voice-preference not_now \
  --sync-preference local_only \
  --idempotency-key profile-onboard-001
```

The same command can be supplied as a JSON object with `--json` or `--input`.
Known languages are an unordered learner choice, not a forced primary or pivot
language. The privacy acknowledgement records the private-local and
never-export defaults; it is not consent to recording, research, contribution,
or peer publication.

Capability consent is independently scoped and also idempotent:

```sh
hapa-language profile consent \
  --purpose voice_capture \
  --revoke \
  --idempotency-key revoke-voice-001
```

Purposes are `voice_capture` and `peer_sync`. `--allow` fails closed with
`capability_unavailable` while that capability cannot honor consent. `--revoke`
remains available, and changing one purpose never changes the other.

## Stored learning transitions

Stored mutations require an operator-supplied idempotency key. Reusing the same
key and identical command returns the original receipt with `idempotent: true`;
reusing it for different content fails closed.

```sh
hapa-language lesson start \
  --card-id C01 \
  --learner-id learner:local \
  --idempotency-key lesson-2026-07-15-001

hapa-language lesson step \
  --lesson-id 'lesson:…' \
  --step scene_elicitation \
  --expected-version 1 \
  --observation '{"outcome":"observed","dimensions":{"recognition":{"value":0.6,"evidence_strength":0.5,"source":"learner_action"}},"response_language":"ja"}' \
  --idempotency-key lesson-step-2026-07-15-001

hapa-language lesson show --lesson-id 'lesson:…'

hapa-language lesson complete \
  --lesson-id 'lesson:…' \
  --expected-version 10 \
  --idempotency-key lesson-complete-2026-07-15-001

hapa-language practice \
  --json '{"card_id":"C01","stage":"novel_application","attempt":{"cue_id":"final.application","response_mode":"typed","response_present":true,"intervention":{"kind":"none","applied":false},"outcome":"successful"},"mastery":{"recognition":{"value":0.8,"evidence_strength":0.8,"evidence_source":"learner_action","uncertainty":0.2,"source_stage":"novel_application","observed":true,"mastery_claimed":false},"production":{"value":0.8,"evidence_strength":0.8,"evidence_source":"learner_action","uncertainty":0.2,"source_stage":"novel_application","observed":true,"mastery_claimed":false},"conceptual_interpretation":{"value":0.8,"evidence_strength":0.8,"evidence_source":"learner_action","uncertainty":0.2,"source_stage":"novel_application","observed":true,"mastery_claimed":false},"confidence":{"value":0.7,"evidence_strength":0.6,"evidence_source":"learner_action","uncertainty":0.4,"source_stage":"confidence","observed":true,"mastery_claimed":false}}}' \
  --idempotency-key practice-2026-07-15-001
```

Every new lesson exposes the nine-stage scene-first sequence in its `lesson`
result. Advance each `current_stage_id` in order; `lesson show` returns the
saved projection and exact `expected_version`/next-stage resume cursor.
Completion before all nine stages fails with `lesson_incomplete`. Observations
are optional and bounded; omission records an evidence gap. See
[LESSON_ENGINE.md](LESSON_ENGINE.md) for the evidence schema, privacy boundary,
and stable errors.

Practice keeps recognition, production, conceptual interpretation, and
confidence separate; supports coded attempt/feedback plus optional
pronunciation/cultural/gesture evidence; and stores raw material only in the
private ledger. The service derives an explicit accepted or zero-credit receipt
and never awards clicks. Reverse an accepted receipt with
`--action reverse_credit --reversal-of 'practice:…' --reason-code
learner.withdrawal --idempotency-key ...`. Full schemas and Character Sheet
semantics are in [PRACTICE_EVIDENCE.md](PRACTICE_EVIDENCE.md).

Add `--dry-run` to any profile, lesson, practice, contribution, or governance
open/action mutation to
run the exact service transition against a transactionally copied, temporary
pair of SQLite ledgers. The clone therefore returns the same stale-version,
step-order, mastery, proposal, consent, and reviewer error codes as a real
transition while the live private/public event history remains unchanged. The
governance HTTP adapters accept the same `dry_run: true` field and return the
same canonical plan as the CLI. A
dry-run does not require an idempotency key and is truth-labelled
`validated_not_applied` / `live_history_unchanged`.

Successful dry-runs return only an allowlisted plan: target type, event delta,
next version, and non-sensitive truth fields. They never echo the submitted
command, learner identity, proposal body, mastery evidence, transcript, or
other private payload.

Private practice, profile, progress, and review history stay in the private
ledger with export class `never`. The CLI does not provide a flag that changes
that custody boundary.

## Consented learning intelligence

The shared service exposes the complete aggregate/review/selection workflow as
JSON-first subcommands:

```sh
hapa-language learning-intelligence status
hapa-language learning-intelligence consent \
  --input consent.json --idempotency-key consent-001
hapa-language learning-intelligence derive \
  --input derive.json --idempotency-key derive-001
hapa-language learning-intelligence withdraw \
  --input withdrawal.json --idempotency-key withdraw-001
hapa-language learning-intelligence propose \
  --input proposal.json --idempotency-key lesson-revision-001
hapa-language learning-intelligence review \
  --input review.json --idempotency-key lesson-review-001
hapa-language learning-intelligence select --input selection.json
```

Each input supplies exact operation authority with
`status: declared_not_verified`, Card and lesson scope, and the documented
expected version. The client-declared actor and role are not credential proof.
Consent is separate from operation authority.
Derivation requires at least five distinct active learners and emits only a
signed minimized teaching-effectiveness candidate. Revision cannot alter
linguistic/cultural truth, requires a different reviewer, preserves the
baseline, and is selectable for later learners only. Add `--dry-run` to consent,
derive, withdraw, propose, or review to execute the exact transition on copied
ledgers and return only a non-identifying plan. Full request shapes, withdrawal
rules, and truth labels are in
[LEARNING_INTELLIGENCE.md](LEARNING_INTELLIGENCE.md).

## Transfer trajectories

Projection reads strict practice across sessions for the same learner and Card:

```sh
hapa-language trajectory project \
  --card-id C05 \
  --learner-id learner:local
```

If the Card declares more than one concrete language, add
`--target-language CODE`. `und` is never selectable. The single concrete C05
target defaults to `it`; C02 and C09 require an explicit target. An optional
repeated `--known-language` list must exactly match the completed learner
profile and cannot establish a primary or pivot language.

Propose a coded, revisable hypothesis with JSON so the evidence boundary is
visible:

```sh
hapa-language trajectory propose \
  --json '{"card_id":"C05","learner_id":"learner:local","lesson_id":null,"concept_domain":"participant_perspective","statement_code":"possible_agent_frame_import","known_language_patterns":[{"language":"English","pattern_code":"agent_subject_frame","relation":"possible_interference"}],"learner_position":"unreviewed","confidence":0.45,"evidence_ids":["practice:…"],"counterevidence_ids":[]}' \
  --idempotency-key trajectory-propose-001
```

Revise only the current head using the returned chain version:

```sh
hapa-language trajectory revise \
  --revision-of 'hypothesis:…' \
  --expected-version 1 \
  --status revised \
  --learner-position confirmed \
  --confidence 0.7 \
  --idempotency-key trajectory-revise-001
```

Revision JSON may replace coded statement, known-language patterns, evidence,
or counterevidence while immutable learner/Card/lesson/target/concept scope is
inherited from the prior head. Status is `revised`, `rejected`, or `withdrawn`;
rejected and withdrawn heads are terminal. `--dry-run` on propose or revise
uses copied ledgers, requires no idempotency key, and returns only a redacted
plan. Applied operations are private, append-only, and replay safe. Projection
and receipts never echo raw transcript, audio, video, hesitation trace, or
other `private_evidence`. The browser capability remains unavailable. See
[TRANSFER_TRAJECTORIES.md](TRANSFER_TRAJECTORIES.md).

## Contribution workflow

```sh
hapa-language contributions propose \
  --card-id C01 \
  --author-id person:author \
  --proposal '{"note":"community review requested"}' \
  --idempotency-key proposal-001

hapa-language contributions review \
  --contribution-id 'contribution:…' \
  --reviewer-id person:reviewer \
  --decision accept \
  --idempotency-key review-001
```

An accepted review produces a `reviewed_candidate`, never
`accepted_for_teaching`. The service still enforces no self-acceptance, private
data denial, explicit version conflicts, and proposal-only authority.

## Evidence review and curated views

Open exactly one deterministic local-private case for an immutable Claim or
stored contribution version:

```sh
hapa-language governance open \
  --target-kind claim \
  --target-id 'hapa://hapa.language/claim/…' \
  --target-version 1.0.0 \
  --opened-by person:steward \
  --idempotency-key governance-open-001

hapa-language governance cases
```

Append an action using the returned `review_case_id`,
`resume.expected_version`, and `resume.previous_action_id`. The nested action
is the same strict object accepted by the API. Copy the case's complete
`target.base_scope` into both scope positions, or supply a valid narrower scope;
do not omit returned time qualifiers:

```sh
hapa-language governance act \
  --input review-action-command.json \
  --idempotency-key governance-action-001
```

`review-action-command.json` contains:

```json
{
  "review_case_id": "review-case:…",
  "expected_version": 1,
  "action": {
    "action": "attest",
    "actor": {
      "actor_id": "person:reviewer",
      "declared_roles": ["community_reviewer"],
      "declared_authority": {
        "status": "declared_not_verified",
        "review_domain": "linguistic_cultural",
        "scope": {
          "languages": ["ja"],
          "regions": [],
          "communities": ["review-required"],
          "age_groups": [],
          "registers": ["scoped-in-card"],
          "interaction_contexts": ["candidate-lesson"],
          "media": ["text"],
          "time": {"as_of": "2026-07-14"}
        }
      },
      "conflict_disclosures": []
    },
    "scope": {
      "languages": ["ja"],
      "regions": [],
      "communities": ["review-required"],
      "age_groups": [],
      "registers": ["scoped-in-card"],
      "interaction_contexts": ["candidate-lesson"],
      "media": ["text"],
      "time": {"as_of": "2026-07-14"}
    },
    "facet": "community_attested",
    "reason": "Scoped community review.",
    "evidence_ids": ["hapa://hapa.language/source/…"],
    "needed_evidence": [],
    "dissent": {"statement": null, "competing_claim_ids": []},
    "resolves_action_ids": [],
    "previous_action_id": null,
    "extensions": {}
  }
}
```

The action vocabulary is `attest`, `challenge`, `narrow`, `defer`,
`deprecate`, `retract`, and `accept_for_teaching`. Evidence must fit one of the
three declared lanes: `linguistic_cultural`, `pedagogical_effectiveness`, or
`rights_provenance`. On these application adapters, the selected lane is sent
as `actor.declared_authority.review_domain`; it is an adapter catalog over the
reusable governance contract's more general descriptive review-domain field.
Claim-validation attestations and teaching acceptance are
bound to `linguistic_cultural`; declaring a pedagogical lane cannot produce a
community, expert, or corpus validation facet. Pedagogical references include
only the latest current eligible public aggregate/review event and current
aggregate identity, never a historical or invalidated version. Private
learner/practice events are never eligible.
Contributions cannot be promoted directly to teaching knowledge.

Project a non-stored local view with `governance view --input
curated-view-command.json`; its body contains `card_id`, a full eight-field
`scope`, and a complete declared `curator` actor. The result preserves competing
Claims, dissent, unresolved decisions, and exclusions and is explicitly
`local_curated_projection_not_consensus`. `--dry-run` is available on `open`
and `act`; it uses copied ledgers and does not require an idempotency key. Full
semantics and stable guardrails are in [GOVERNANCE.md](GOVERNANCE.md).

## Artifact lineage workbench

The CLI calls the same conflict projection and mutations as the API and browser:

```sh
hapa-language lineage conflicts
hapa-language lineage actions
hapa-language lineage conflict 'urn:hapa:language:claim-branch:…'
```

Copy `projection_digest` and exact ArtifactRefs from the workbench, then append
a local-private action:

```sh
hapa-language lineage act \
  --input lineage-action.json \
  --idempotency-key lineage-fork-001
```

`lineage-action.json` uses
`schema_version: hapa.language.lineage-action-command.v1` and action
`fork`, `cite`, `compatible_merge`, `supersede`, or `retract`. It includes the
actor and exact Card ID/version, exact `inputs`, optional exact `result`, scope,
evidence/governance references, typed presentation operation, and
`expected_projection_digest`. The core derives the origin key, action ID,
expected heads, inverse, and receipt. Citation inputs and evidence must match
the selected Card's exact Claim/Source closure.

`compatible_merge` is presentation-only. It becomes Phase A
`merge/presentation_mvr`, takes at least two inputs and typed presentation
metadata, and has no result. It never settles or rewrites epistemic branches.

Queue the minimized receipt-only public event:

```sh
hapa-language lineage publish \
  --json '{"action_id":"urn:hapa:language:lineage-action:…","expected_version":1,"mode":"queue"}' \
  --idempotency-key lineage-publish-001
```

Queue mode returns `local_unacknowledged`; `mode: push` requests the verified
Hypercore path and returns `acknowledged` only after its immutable receipt is
recorded. If the runtime is unavailable or append fails, the durable queued
state remains truthful. `--dry-run` supports queue mode only and operates on
copied ledgers.

List or update exact signing-key trust:

```sh
hapa-language lineage trust
hapa-language lineage trust \
  --json '{"key_id":"peer:exact-key","state":"trusted","reason_code":"manual_review","expected_version":0}' \
  --idempotency-key lineage-trust-001
```

Trust is local-private and non-exportable. Unknown keys quarantine; actor/feed
aliases never inherit trust, and a key pin never claims cultural authority.
See [CONFLICTS_AND_LINEAGE.md](CONFLICTS_AND_LINEAGE.md).

## JSON-LD interchange

Export all Cards to standard output, or select Cards and atomically create a
new file:

```sh
hapa-language export
hapa-language export --card C01 --card C02 --output selected.jsonld.json
```

Existing output files are never overwritten. Import is verification-only in
this prototype and requires an explicit dry-run:

```sh
hapa-language import --input selected.jsonld.json --dry-run
cat selected.jsonld.json | hapa-language import --input - --dry-run
```

The result `verified_not_imported` means the bundle contract and references
passed validation; it does not mean bytes, claims, or authority were adopted.

## Peer sync truth states

```sh
hapa-language sync status
hapa-language sync doctor
hapa-language sync init --json '{"feed_id":"bundle:c01:origin","feed_type":"bundle"}' --idempotency-key sync-init-c01
hapa-language sync inspect --json '{"feed_id":"bundle:c01:origin"}'
hapa-language sync verify --json '{"feed_id":"bundle:c01:origin"}'
hapa-language sync pull --input sparse-selection.json --idempotency-key sync-pull-c01
hapa-language sync push --json '{"event_id":"urn:hapa:language:event:…"}' --idempotency-key sync-push-event
```

The parity action set is `status`, `doctor`, `init`, `catalog`, `select`,
`append`, `verify`, `inspect`, `push`, and `pull`. Every action uses the same
service method and result/error shape as the protected API. `init`, `select`,
`append`, `push`, and `pull` require `--idempotency-key`; those actions also
accept `--dry-run`, which invokes shared-core validation and returns
`no_feed_replica_or_custody_mutation` without echoing the supplied payload.

`status` may return `ok: true` with `available: false`: that is a successful
query about an unavailable adapter, not a successful sync. `append` returns a
real, re-verified Hypercore receipt but does not update SQLite publication
custody. `push` accepts only an already stored, signed public event with a
pending intent and reports `acknowledged: true` only after SQLite accepts the
exact receipt. `select` and `pull` are literal-loopback sparse transfer actions
and leave origin publication unchanged. Catalog selection does not grant peer
trust or publish a catalog.

The source checkout has the tested sidecar and locked Node dependencies. The
wheel packages the sidecar sources, manifest, and exact lockfile, but excludes
platform-specific `node_modules`; installed-wheel doctor therefore reports
`unavailable` until the pinned Hypercore dependencies are installed beside the
packaged sources. API/CLI support does not imply remote ingestion support: the
recovery browser can inspect and annotate already retained peer snapshots, but
it does not discover or pull peers.

## Offline recovery center

```sh
hapa-language sync recovery status
hapa-language sync recovery list
hapa-language sync recovery show 64-lowercase-hex-digest
hapa-language sync recovery verify \
  --snapshot-digest 64-lowercase-hex-digest \
  --replica-id exact-replica \
  --expected-replica-version <replica_current_version> \
  --idempotency-key recovery-verify-001
```

The remaining mutations are `materialize`, `retry`, `rebase`, and `discard`.
They accept the same replica CAS fields; retry additionally requires
`--prior-operation-id`, and rebase requires both `--snapshot-digest` and
`--target-snapshot-digest`. Every mutation supports `--json` or `--input` as
an alternative to individual flags and supports `--dry-run`. A non-dry-run
mutation requires an idempotency key.

`<replica_current_version>` is a placeholder for the integer returned by the
latest status/detail read. Verify, materialize, retry, rebase, and discard do
not increment it; only committing a new versioned snapshot advances the
replica head. Separate same-head workflow commands therefore use the same
value unless a new snapshot commit occurs.

Status, list, show, and every mutation call the same `HapaLanguageService`
methods as the protected API. Their results preserve separate network,
resident, peer, publication-intent, and acknowledgement facts. Retry records a
local retry operation without attempting a network transfer; discard retains
immutable content-addressed bytes. Refresh after a
`replica_version_conflict` and use the newly returned
`replica_current_version`; never guess or locally increment it. Full semantics
are in [OFFLINE_RECOVERY.md](OFFLINE_RECOVERY.md).

## Backup and recovery

```sh
hapa-language backup status
hapa-language backup create --dry-run
hapa-language backup create --idempotency-key backup-2026-07-15 --acknowledge-private-plaintext
hapa-language backup create --destination /encrypted-volume/hapa-backup --idempotency-key offsite-2026-07-15 --acknowledge-private-plaintext
hapa-language backup verify ~/.hapa-language/backups/backup-…
hapa-language backup restore /path/to/backup --dry-run
```

Backups include both SQLite ledgers and contain private data. The implemented
bundle is a plaintext owner-selected copy, not an encrypted archive. Creation
therefore requires an explicit acknowledgement and, like other stored
mutations, an idempotency key. The CLI, API, and shared service return the same
status, create receipt, verification result, and restore-dry-run result.
Owner-selected paths are resolved before use and the resolved path is returned;
existing parent-directory permissions are preserved. Creation dry-run checks
destination eligibility without writing. Status inventories only verified
managed or receipt-backed bundles and reports unsafe/invalid inventory without
claiming that backup is healthy.
`restore` is deliberately verification-only while an adapter process is live:
it reports `verified_not_restored` and leaves live databases unchanged. The
in-process recovery manager retains the guarded replacement primitive for an
offline, confirmed operator workflow.

## Operations

```sh
hapa-language init
hapa-language doctor
hapa-language smoke
hapa-language serve
```

`init` opens/migrates both ledgers and verifies readiness. `doctor` treats peer
sync as optional for local operation while embedding its sanitized dependency
doctor. `smoke` runs reads, onboarding, idempotent learning transitions, private
practice, a cross-session C05 trajectory proposal/revision/projection and
projection rebuild, JSON-LD dry-run, and chain verification in an isolated
temporary state root. If the pinned peer runtime is available, that same
temporary root also exercises feed init, signed append, idempotent receipt
replay, inspect, and verify without ambient state or network.

`serve` and its compatibility alias `bootstrap` both launch the loopback UI/API
and emit one startup JSON object before blocking. The object contains a clean
URL and non-secret connection metadata. The first-party page automatically
creates or resumes its short-lived same-origin session; there is no browser
code to copy, paste, log, commit, or send to another host.

```json
{"browser_session_bootstrap":"automatic_same_origin","host":"127.0.0.1","manual_bootstrap_required":false,"ok":true,"port":8893,"status":"serving","url":"http://127.0.0.1:8893/"}
```

Stop the foreground server with Ctrl-C. It binds only to a literal loopback
address and shares the API's session, CSRF, origin, and request-hardening rules.

For the macOS/local background lifecycle, use:

```sh
hapa-language launch --open
hapa-language server status
hapa-language server bootstrap
hapa-language server stop
hapa-language server repair
```

`launch` starts only after readiness passes, or reuses the exact managed
loopback process. It prints the clean URL and reports
`browser_session_bootstrap: automatic_same_origin`; it stores only an
authority-free owner-readable runtime receipt. `server status`, `server
bootstrap` readiness inspection, and stop prove the opaque instance before
sending bearer authority, then compare protected status instead of trusting a
PID file alone. `server bootstrap` returns no browser secret. `server repair`
removes only a locked, still-matching dead receipt.
See [PACKAGING_AND_LIFECYCLE.md](PACKAGING_AND_LIFECYCLE.md) for clean-wheel,
code-slot rollback, and macOS launcher evidence.
