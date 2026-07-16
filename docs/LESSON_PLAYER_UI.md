# Hapa Language lesson player UI

Status: implemented browser client for the private lesson-engine contract; candidate pedagogy, not evidence of learning effectiveness

The Practice Room renders the canonical lesson plan returned by the protected
local service. It does not invent translations, forms, graph relations,
evidence, review dates, or pedagogical authority. Candidate Card context,
private learner observations, and the eventual review handoff remain visibly
separate throughout the route.

## Scene-first route

The resident context rail keeps the selected Card, languages, duration, route
progress, and four evidence dimensions visible beside the current stage. Every
lesson uses the service's fixed order:

1. `scene_elicitation`
2. `transfer_detection`
3. `contrast_construal`
4. `forms`
5. `residual`
6. `production`
7. `teach_back`
8. `contribution_invitation`
9. `delayed_review_handoff`

The scene appears before form labels. Contrast, construal, form, and residual
panels use only objects returned through the Card's protected graph references.
When an expected object is absent, the player names that absence instead of
manufacturing an equivalent.

Recognition, production, interpretation, and confidence have independent
controls and independent readouts. `Not yet` is a valid observation, not a
failure state. Completion displays the server's observed and missing dimensions
and preserves `mastery_claimed: false`.

## Language and input paths

English is never required. Free-response prompts accept any known language,
transliteration, private shorthand, or a description of sign, gesture, or
sketch. Production and teach-back also provide no-transcript and omitted paths.
Microphone capture is neither requested nor implied, so text, keyboard, sign,
gesture, and mental/no-transcript responses remain truthful complete paths.

Keyboard controls are additive:

- `Alt` + left/right moves through available stages;
- `Ctrl`/`Command` + `Enter` continues;
- `Escape` returns focus to the lesson stage;
- ordinary native Tab, radio, textarea, and button behavior remains intact.

## Data custody

Raw textarea content is page-only. It is never included in a lesson checkpoint
or the final practice command. A checkpoint sends only the bounded lesson
observation contract: outcome, the relevant independent numeric dimensions,
safe error codes, a short response-language code when page text was used, and
the contribution intent at its one valid stage.

The final private practice receipt is reconstructed only from the saved lesson
projection:

- four server-returned dimension summaries;
- stage IDs, outcomes, and coarse response modes from the coded stage trace;
- `raw_content_stored: false`;
- no-response-language requirement and private/non-exportable custody codes.

Consequently a reload cannot recover raw notes, and the UI says so. Browser
storage, IndexedDB, cookies written by client script, and embedded bearer tokens
are not used. The browser also does not persist a lesson ID. A person can enter
the private ID explicitly when the protected GET route is advertised.

Contribution is a separate boundary. The lesson records only `declined`,
`considering`, or `draft_requested`; it does not copy private entries, create a
proposal, publish a claim, or change teaching knowledge. A Studio link appears
only after completion for an interested learner, and opening it still creates
nothing automatically.

## Capability preflight and recovery

A new lesson is writable only when the current authority, fresh in-memory CSRF
token, and all four advertised mutation routes are present:

- `POST /v1/lessons/start`
- `POST /v1/lessons/step`
- `POST /v1/practice`
- `POST /v1/lessons/complete`

The start controls remain disabled and explain the degraded state when any
part is absent. This preflight prevents a learner from entering a nine-stage
route that the current service cannot finish.

After a page reload, the first-party UI automatically resumes a valid local
session cookie and recovers its CSRF value into page memory, or creates a new
short-lived session if the old one expired. Once that connection succeeds,
`GET /v1/lessons/{lesson}` restores the checkpoint and coded dimension
summaries and Continue uses the new page-memory authority. Connection failure
stays visible and offers Retry; it is never presented as permission to mutate.
A stale version or out-of-order checkpoint offers protected recovery without
overwriting entries still visible in the current page.

Practice and completion idempotency keys are deterministic hashes of their
operation and saved `lesson_id`. Their command bodies are derived from the same
saved projection. If practice succeeds but completion fails, reconstructing the
session and retrying replays one identical private practice operation rather
than creating a duplicate. Per-stage keys remain stable for retries within the
open page, while a later protected recovery advances from the service's saved
checkpoint.

## Completion and delayed review

The final handoff does not calculate a review timestamp in the browser. Before
completion it describes only the returned interval policy. After the protected
completion receipt, it renders the exact `review_due_at`/delayed-review time and
the service's completion quality. The Character Sheet refreshes from the
private progress and review endpoints and keeps all four dimensions separate.

## Responsive and accessibility audit

The lesson console has a contained scrolling stage body and an in-flow action
rail so long radio groups cannot slide underneath the controls. At narrow
widths, the context and stage stack, ratings become single-column, and the
action rail becomes a two-button grid above the persistent mobile navigation.

The UI includes visible focus, semantic headings and fieldsets, live save/error
status, an accessible progress label, reduced-motion behavior, forced-colors
fallbacks, and minimum control heights. The focused automated suite checks the
nine stages, four dimensions, route preflight, deterministic reconstructed
replay, raw-text exclusion, explicit resume behavior, keyboard paths, and the
action-rail overflow regression. Browser audit targets are 1280 × 720 desktop
and 390 × 844 mobile viewports.
