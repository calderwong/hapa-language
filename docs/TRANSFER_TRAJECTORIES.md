# Conceptual transfer and learning trajectories

Status: domain, schema, private service custody, loopback API, and JSON CLI are
implemented. Browser trajectory controls remain explicitly unavailable.

## Evidence boundary

Hapa Language records conceptual transfer only as a learner-owned, revisable
hypothesis. A repeated form error, a selected answer, a confidence value, or a
facilitator's interpretation does not become a fact about how somebody thinks.
Every record carries the literal truth label
“revisable_hypothesis_not_personal_fact,” supporting and counterevidence IDs,
the learner's current position, confidence, and append-only revision lineage.

“Confirmed” means the learner has acknowledged that hypothesis as their current
interpretation. It is not independent verification, pedagogical proof, a stable
personal attribute, or a mastery claim. The private projection states each of
those negative claims explicitly.

A “possible_interference” pattern must resolve to a practice event with a coded
linguistic-form or conceptual-framing error. Other relations can represent a
possible influence, bridge, or alternative explanation. They remain hypotheses
even when repeated, and can be disputed, revised, rejected, or withdrawn.

## Known-language set and no pivot

Known languages and varieties are an unranked set of zero through twelve
learner-declared labels at the reusable domain boundary. The integrated local
profile onboarding flow currently requires one through twelve labels. A learner
does not need to name a “primary language,” and English receives no special
role. Labels are normalized to Unicode NFC, bounded to 64 characters, and the
projection always exposes a null pivot language.

A hypothesis can name multiple possible patterns across the declared set. This
supports multilingual backgrounds without reducing an observed error to one
language. A pattern may only reference a language or variety declared for that
private trajectory. No hypothesis is required when the learner has declared no
known-language background or the evidence does not support one.

## Complete nine-stage path

The accountable path is:

1. initial interpretation;
2. confidence;
3. attempt;
4. error or hesitation;
5. intervention;
6. revised interpretation;
7. application in a novel context;
8. delayed recall;
9. spontaneous later use.

Evidence is ordered chronologically by canonical UTC observed_at, with event_id
as the explicit deterministic tie-breaker. The projection reports both stage-set
coverage and the canonical ordered prefix. Merely observing all nine stage names
is not enough: complete_ordered_path is true only when the full nine-stage
sequence exists in chronological order. An out-of-order set is reported as
all_stages_out_of_order, never as complete.

Delayed recall and spontaneous use commonly happen in later lessons. Events
therefore share learner and Card scope but may span lesson IDs and lesson
versions. The projection retains the sorted lesson sets and each event's
original lesson ID/version.

## Form, concept, and provenance

Linguistic-form errors and conceptual-framing errors are separate coded rows,
each linked to the event that supplied it. One code cannot occupy both
taxonomies. A transfer hypothesis also projects the error domains actually
present in its supporting evidence.

Recognition, production, conceptual interpretation, confidence, pronunciation,
retention, gesture, and other supported dimensions remain separate evidence
streams. Each projected dimension retains value, strength, source, uncertainty,
source stage, and observed state. Every dimension keeps mastery_claimed false.

Hypothesis evidence and counterevidence must resolve inside the trajectory and
cannot come from the future. A non-null hypothesis lesson_id constrains every
referenced event to that lesson. A null lesson_id is the explicit cross-session
hypothesis scope; it is not an accidental wildcard.

## Append-only revision lineage

A candidate is a root with no predecessor. A revised, rejected, or withdrawn
record names the immediately prior hypothesis, uses a new ID and later
timestamp, and cannot change learner, Card, lesson scope, target language, or
concept domain. Rejected and withdrawn records are terminal.

The projector requires every ancestor, rejects cycles and forks, and allows one
current head per root. Distinct candidate roots explicitly represent independent
or competing explanations. Semantically identical candidates must use one
revision chain rather than silently creating duplicate roots. Source records are
never overwritten or deleted by a revision.

## Private deterministic projection

Both source hypotheses and projections are private_learner. A source hypothesis
may be marked private_backup; a projection is always export_class never.
Public-feed export is rejected.

The projection includes coded outcomes, interventions, feedback, dimension
evidence, hypothesis lineage, and provenance IDs. It excludes private evidence,
raw attempts, transcripts, audio, video, and hesitation traces. Input event,
language, pattern, evidence-ID, and hypothesis ordering is normalized so
equivalent collections produce the same projection.

[The trajectory schema](../schemas/trajectory.schema.json) commits both the
strict source-hypothesis object and the exact private projection shape under
$defs.learningTrajectoryProjection. Tests compare required and allowed fields
against the runtime constants so field drift fails the focused gate.

## Integrated private service and surfaces

Trajectory operations require a completed learner profile. Practice projection
collects current strict learner-event records across lessons when learner and
global Card identity match. Records whose retention state is `withdrawn` or
`deleted` are excluded; `deletion_requested` remains present until the requested
deletion is actually applied. Legacy practice records are not silently relabeled
as strict trajectory evidence.

The target is a canonical language code declared by the Card. If exactly one
non-`und` language is declared, it is the default. Cards with multiple concrete
languages require an explicit target. `und` can never be selected, and no
request can introduce a target outside the Card. Optional request-level known
languages must equal the saved profile set; they cannot override it.

Each independent root is stored as one private aggregate containing the full
linear coded history, current head, and version. Proposal and revision events
remain append-only. Revision requires the immediate head plus its
`expected_version`; a competing or stale write cannot create a fork. Replay is
checked before current-head validation, so a successful response remains safely
retryable after later revisions. Projection rebuilds recreate the same chain
heads from the immutable private event ledger.

The protected surfaces are:

- `POST /v1/trajectories/project` for a non-storing projection;
- `POST /v1/trajectories/hypotheses/propose` for a root candidate;
- `POST /v1/trajectories/hypotheses/revise` for a new chain head;
- `hapa-language trajectory project|propose|revise` for the JSON CLI.

Proposal and revision require an idempotency key when applied. Their API and CLI
dry-runs execute the exact transition against copied ledgers and return a
redacted plan without changing live history. No trajectory response returns raw
practice, transcripts, audio, learner pattern prose, or private media. The
capability inventory reports API and CLI available and browser UI unavailable;
there is no hidden or implied browser control.

## Seed acceptance fixtures

- C05, Italian mi manchi: an English agent-subject frame can be represented as
  possible_agent_frame_import only when linked to coded evidence. The Card's
  preserve note prevents the harmful label “backwards English.” Form/clitic
  evidence remains separate from participant-perspective evidence.
- C01, Japanese ko/so/a: a possible two-way-to-three-way demonstrative
  interference and a learner-declared Indonesian bridge can coexist in one
  revisable hypothesis. Neither is an invariant theory of English, Indonesian,
  Japanese, or the learner.

These fixtures exercise candidate Cards and scoped evidence; they do not upgrade
either Card to accepted teaching content.
