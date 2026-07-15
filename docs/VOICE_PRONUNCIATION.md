# Voice Pronunciation Lab

Status: integrated browser-UI-only recorder, host policy, coded evidence, and live audit complete
Evidence schema: `hapa.language.pronunciation-evidence.v1`
Persisted seam: optional `mastery.pronunciation` row in `hapa.language.practice-evidence.v2`

## Product boundary

Voice Pronunciation Lab is an optional private self-observation surface inside the
production phase. It is not speech recognition, pronunciation assessment, accent
scoring, reference-audio comparison, language identification, biometric analysis,
or proof of mastery. It works with any language or variety and explicitly welcomes
natural code-switching. No pivot language or language label is required.

The browser recording is only a temporary mirror for the learner. The application:

- requests microphone permission only after an unchecked, per-attempt consent box
  and a learner-activated Start button;
- uses browser `MediaRecorder` and a session-only Blob/object URL;
- shows a recording state, bounded 30-second timer, Stop, native playback, and
  explicit Delete control;
- never sends audio bytes, a Blob URL, MIME/device detail, duration, permission
  history, language labels, or a transcript to the service;
- never invokes speech recognition, transcription, speech scoring, or cloud media
  processing;
- never automatically publishes, contributes, exports, backs up, or stores raw
  audio; and
- keeps text/sign, spoken-without-transcript, and explicit omission as complete
  practice paths.

Browser MediaRecorder/permission state, the protected host voice capability,
browser feature policy, session-Blob playback policy, and the protected coded-practice
route are five separate visible readouts. Runtime browser support is never inferred
from the host capability, and the host capability never claims device permission.

## Per-attempt lifecycle

1. Consent starts false for every recording attempt. A profile preference or prior
   browser grant never checks it.
2. Start requests `getUserMedia({audio:true, video:false})` only after that consent.
3. Audio chunks stay in the open page. Stop creates one session Blob and object URL
   for native playback.
4. Consent expires when recording stops. A new attempt requires a new checkbox
   action. Existing audio must be deleted before another recording starts.
5. Delete stops tracks, clears chunks/Blob, revokes the object URL, clears the
   `session_audio` path and transient observation inputs, and removes any unsealed
   coded row.
6. Leaving the production phase, leaving Practice, going offline, recovering a
   lesson, completing, becoming unauthorized, changing lessons, or closing the page
   stops tracks, clears bytes, revokes the URL, and resets attempt consent.

After a successful production checkpoint, the page may seal the exact seven-field
coded row, then performs the media teardown. The sealed object contains no capture
mode or media fact. Consequently, a later practice request cannot claim that audio
still exists or that a `session_audio` mode remains active. Explicit Delete before
that checkpoint removes the observation instead.

## Exact coded row

Pronunciation stays optional and separate from recognition, production, conceptual
interpretation, and core confidence. The final protected practice request may add
only this exact `mastery.pronunciation` object:

```json
{
  "value": 0.5,
  "evidence_strength": 0.25,
  "evidence_source": "self_report",
  "uncertainty": 0.5,
  "source_stage": "attempt",
  "observed": true,
  "mastery_claimed": false
}
```

The deterministic mappings are:

| Learner control | Coded value |
| --- | --- |
| Not yet / With support / Independent | `0` / `0.5` / `1` pronunciation value |
| Pronunciation confidence | `uncertainty = 1 - confidence` |
| One observation / repeated or replayed | `0.25` / `0.5` evidence strength |
| Evidence source | always `self_report` |
| Trajectory | always `attempt` |
| Mastery | always `false` |

`self_report` is preserved but not credit-eligible. Session playback cannot elevate
it to learner action, direct observation, independent verification, or a stronger
truth state. Text/sign and “Not today” paths omit the optional row instead of
inventing unobserved ability. The Python helper in `hapa_language/voice.py` builds,
validates, and canonically serializes the same exact row; the standalone JSON Schema
closes unknown fields.

## Degraded-state contract

| State | Visible behavior | Complete alternative |
| --- | --- | --- |
| Permission denied | No bytes retained; consent resets | Fresh consent retry, spoken without transcript, text/sign, or omit |
| No device | No capture attempt represented as successful | Spoken without transcript, text/sign, or omit |
| MediaRecorder/getUserMedia unsupported | Start remains disabled | Spoken without transcript, text/sign, or omit |
| Insecure context | No permission request | Relaunch on protected loopback, or use another path |
| Host voice capability absent | Browser support remains a separate readout | Spoken without transcript, text/sign, or omit |
| Browser feature policy blocked | Host capability remains a separate readout | Spoken without transcript, text/sign, or omit |
| Blob playback CSP blocked | Capture remains disabled before bytes are created | Spoken without transcript, text/sign, or omit |
| Device busy/error | Tracks/chunks are cleared; consent resets | Retry with fresh consent or use another path |
| Offline | New capture is paused; active media is torn down | Page-only choices remain; coded checkpoint waits for service |
| Service route unavailable | Browser status is not relabeled as writable service support | Continue page-only; reconnect before checkpoint |

The UI never substitutes a fake transcript or availability claim.

## Integrated host boundary

The host gate is now explicit and tested:

- the HTML meta policy and static response CSP both include
  `media-src 'self' blob:`;
- `Permissions-Policy` is exactly
  `camera=(), microphone=(self), geolocation=()`;
- `voice_pronunciation` is a protected, browser-UI-only capability whose host
  policy is available while MediaRecorder and device permission remain
  `unknown_until_runtime`;
- the capability fixes consent at `explicit_per_attempt`, raw-audio custody at
  browser page memory, and upload, storage, cloud processing, transcription, and
  speech scoring at unavailable/none; and
- there is no capture API route. `/v1/practice` remains the coded-row route and
  receives no audio.

The Start control fails closed unless the complete host contract, browser APIs,
browser feature policy, and Blob playback policy are present. A profile voice
preference remains only a reminder; it cannot become standing microphone consent.

## Live audit

The 2026-07-15 loopback audit covered a 1440×1000 desktop viewport and a 390×844
mobile viewport. Chrome exposed MediaRecorder and confirmed the same-origin feature
and playback policies, but its permission prompt was not controllable from the
automation surface and correctly remained in the visible pending state. That attempt
was canceled through Delete, exercising the late-permission discard guard.

A temporary, visibly labeled generated-silence fixture then exercised the production
application's real record, Stop, Blob/object-URL playback, native keyboard playback,
coded preview, and explicit Delete lifecycle. A separate visibly labeled deterministic
denial proved `permission_denied`, unchecked consent, no Blob/playback, and complete
no-transcript alternatives. The fixture was removed before final tests; no audit hook
ships in `web/app.js`.

The audit also found and fixed a desktop grid defect that collapsed the Voice Lab to
its header. The panel now contributes its max-content height to the scrollable lesson
grid; the full controls render without overlapping the resident action bar. Evidence
screenshots are named `voice-pronunciation-desktop-deterministic-playback.png`,
`voice-pronunciation-desktop-coded-receipt.png`,
`voice-pronunciation-desktop-ready-policy.png`,
`voice-pronunciation-mobile-deleted.png`,
`voice-pronunciation-mobile-no-transcript.png`, and
`voice-pronunciation-mobile-permission-denied.png`. The final shipping build was
also recaptured at the mobile breakpoint as
`voice-pronunciation-mobile-ready-policy.png` after the audit fixture was removed.

## Accessibility and interaction

The recorder uses native buttons, checkbox, radio groups, and audio controls.
Recording state is a polite live region; the timer is visible without announcing
every tick. Labels explain disabled evidence controls and alternatives. Focus uses
the existing high-contrast ring, controls retain at least the shared 42-pixel target,
and the layout collapses to one-column capability/receipt grids with a two-column
mobile action grid. Forced-colors and reduced-motion modes retain borders, selected
states, labels, and non-animated status changes. Keyboard-only and screen-reader
paths do not depend on drag, hover, or pointer gestures.

## Hapa Neoblade design audit

Audit scope: integrated Voice Lab production-phase surface, desktop and mobile
breakpoints, real browser readiness/pending-permission behavior, deterministic
record/play/delete and denial paths, and exact coded-receipt preview.

| Dimension | Score | Evidence |
| --- | ---: | --- |
| A. Tokens and identity | 2/2 | Existing Neoblade color, type, radius, focus, and truth-state tokens; no parallel palette |
| B. Cards and components | 2/2 | Resident lesson console, bounded panel, native controls, status badges, and coded receipt readouts |
| C. Motion | 2/2 | No decorative recorder animation; reduced-motion remains complete |
| D. Operator functionality | 2/2 | Desktop/mobile controls, native keyboard playback, delete recovery, no-transcript path, and denial state audited live |
| E. Protocol gates | 2/2 | Per-attempt consent, separate host/browser truths, exact CSP and Permissions Policy, raw-media teardown, exact coded row |
| **Total** | **10/10 · Grade A** | Integrated truth-safe release; no raw-media or capture-API expansion |

## Verification

Focused deterministic coverage lives in:

- `tests/test_voice.py` for exact helper/schema mapping and practice-v2 parity;
- `tests/test_voice_pronunciation_ui.py` for policy separation, consent, MediaRecorder
  lifecycle, deterministic permission denial, degraded copy, raw-free final payload,
  teardown and desktop layout invariants, responsive behavior, reduced motion, and
  forced colors;
- `tests/test_web_security.py`, `tests/test_service.py`, and
  `tests/test_api_contract.py` for the exact headers and truth-labeled UI-only host
  capability; and
- the existing lesson and Contribution Studio harnesses, which continue to prove
  that page-only content does not enter checkpoint or proposal payloads.

The teardown runtime test specifically proves that phase exit leaves no Blob,
object URL, active consent, capture-complete flag, `session_audio` mode, or transient
pronunciation inputs. It also proves the later practice mastery contains only the
exact sealed row. Explicit Delete proves that even the sealed row is absent.

Final release gates on 2026-07-15 passed JavaScript syntax validation, JSON Schema
parsing, 31 focused voice/security/contract tests, all 215 repository tests, and
whitespace-error validation.
