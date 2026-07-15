# Contribution Studio UI

Status: implemented and browser-verified on 2026-07-15. The studio is a proposal-only client for the protected contribution contract. It does not expose review, publication, withdrawal, Card editing, or teaching-acceptance controls.

## Product boundary

Contribution Studio turns an explicit contributor intent into a new, minimized private candidate. It never converts a lesson attempt into a contribution. The selected Card supplies inspectable context and safe public reference defaults only; lesson answers, learner records, session identifiers, transcripts, recordings, biometrics, and private notes are not read by the contribution payload builder.

The interface keeps three operator surfaces visible:

1. Selected Card context: Card identity, version, truth state, language scope, claim/source counts, evidence gaps, and source references.
2. Candidate workbench: proposal kind, attribution, statement, claim triple, full scope, evidence, rights, confidence, uncertainty, dissent, and extensions.
3. Private proposal ledger: loading/empty/error/unauthorized states, selectable candidates, and receipt inspection.

The authority copy is deliberately redundant: saving does not edit the Card, publish knowledge, or grant teaching authority. Evidence Review Studio remains a separate governed authority.

## Protected contract

The client requires the capability inventory to advertise both routes before enabling mutation:

- `GET /v1/contributions` requires an authenticated same-origin session. It returns `{ ok, count, contributions }`. A valid session without page-scoped CSRF remains useful in read-only mode.
- `POST /v1/contributions/propose` requires the authenticated session, an advertised POST capability, `X-Hapa-CSRF`, and `Idempotency-Key`. It returns `{ ok, receipt, contribution }`.

The service contribution envelope is authoritative. It records `status: proposed`, private partition receipt data, version, author, Card candidate code, scope, sources, and license. The response’s teaching-acceptance marker remains false for a proposal. The UI labels a list-only record honestly when event receipt fields are unavailable after a page reload.

## Command shape

The exact JSON sent by the browser has this structure:

```json
{
  "card_id": "CARD-CODE",
  "author_id": "contributor:public-name-or-pseudonym",
  "proposal": {
    "schema_version": "hapa.language.contribution-proposal.v1",
    "kind": "correction",
    "status": "candidate_proposal",
    "statement": "A scoped candidate statement",
    "author": {
      "actor_id": "contributor:public-name-or-pseudonym",
      "attribution_mode": "named_or_public_pseudonym"
    },
    "claim": {
      "subject_id": "hapa:card:…",
      "relation": "corrects",
      "object": {
        "kind": "statement",
        "id": null,
        "value": "A scoped candidate statement"
      }
    },
    "scope": {
      "languages": ["English"],
      "regions": [],
      "communities": [],
      "age_groups": [],
      "registers": [],
      "interaction_contexts": [],
      "media": [],
      "time": { "from": null, "to": null }
    },
    "evidence": {
      "references": ["claim:…"],
      "source_ids": ["source:…"],
      "note": "Relevance, conflicts, and gaps"
    },
    "rights": {
      "license": "CC-BY-4.0",
      "rights_note": "Contributor’s rights basis",
      "consent_note": "Applicable consent limits"
    },
    "confidence": {
      "value": 0.55,
      "basis": "Evidence basis",
      "uncertainty": "Known sampling gap"
    },
    "dissent": {
      "note": "Competing interpretation remains",
      "competes_with": ["claim:…"]
    },
    "authority_boundary": "independent_review_required",
    "extensions": {}
  },
  "scope": {
    "languages": ["English"],
    "regions": [],
    "communities": [],
    "age_groups": [],
    "registers": [],
    "interaction_contexts": [],
    "media": [],
    "time": { "from": null, "to": null }
  },
  "source_ids": ["source:…"],
  "license": "CC-BY-4.0"
}
```

`scope`, `source_ids`, and `license` are mirrored at the command root because the current service stores those supported fields in the contribution envelope. The complete proposal remains nested and is preserved by the service. Blank scope facets are explicit empty arrays; the time object is present with nullable boundaries.

## Stable replay

The browser recursively sorts object keys and serializes the command to canonical JSON. SHA-256 of those exact bytes becomes `contribution-propose:<64 lowercase hex characters>`. The same canonical string is used as the POST body and as the digest input.

This gives the retry behavior three useful properties:

- reconstructing the same proposal produces the same bytes and key, including after a reload;
- retrying the unchanged proposal returns the original receipt with `receipt.idempotent: true` and does not duplicate the ledger record;
- changing any submitted field changes both canonical bytes and the key.

The key is deterministic metadata, not a credential. Session and CSRF checks remain independent.

## Privacy gate

The client has no file input and never reads lesson state in `contributionCommand()`. Before POST it recursively scans the complete command, including unknown extension fields.

Core blocked keys mirror the service boundary: biometric templates, camera/microphone recordings, hesitation patterns, learner identity/profile/email, mastery evidence, private notes, raw attempts/audio/transcripts/video, recording bytes, sensitive attributes, and voiceprints. The client additionally blocks lesson/session/private IDs, lesson answers, transcript/audio/video aliases, and credential-bearing key names. Key normalization catches snake case, kebab case, spaces, and camel case before comparison.

String screening additionally rejects:

- the `HAPA_PRIVATE_CANARY_` marker;
- learner, lesson, or session identifier forms;
- raw transcript and recording/capture language;
- biometrics, voiceprints, hesitation patterns, mastery evidence, and private-note language;
- credential-like CSRF or bearer tokens;
- teaching self-promotion markers.

All three acknowledgements are required: rights/permission, private-data minimization, and candidate-only authority. Invalid extensions JSON, a non-object extension, a native validity failure, or any privacy finding disables submission and produces a written alert.

This client gate is defense in depth. The service remains the final recursive public-payload scanner and rejects prohibited private or promotion material independently.

## Operational states

- Loading: GET is in flight and the list is marked busy.
- Empty: the protected route returned zero contributions.
- Read-only: GET is advertised and authenticated, but CSRF or POST capability is absent.
- Unauthorized: the same-origin session is missing or rejected.
- Offline/error: no contribution state is inferred; retry is available.
- Saving: the exact minimized bytes are in flight.
- Saved: a first private write was acknowledged.
- Replay confirmed: the service marked the stable retry idempotent.
- List-only receipt: contribution facts remain inspectable, while event ID/digest/operation are labeled unavailable rather than invented.

The interface never caches credentials, contribution state, or form data in browser storage. The current-page receipt is memory-only.

## Accessibility and responsive behavior

- Semantic headings, fieldsets, labels, descriptions, live status regions, alerts, and a listbox/option proposal ledger are present.
- Native required controls and `reportValidity()` provide field-level keyboard/browser feedback.
- `Ctrl/Command+Enter` submits only when the complete gate is ready. `Escape` returns focus to selected Card context. Arrow keys plus Home/End move through ledger candidates.
- At desktop width, context, workbench, and ledger are independent contained scroll lanes with resident headers and a resident submit rail.
- At tablet width, context and form remain paired and the ledger becomes a full-width inspection lane.
- At mobile width, all lanes stack into document flow; selecting a candidate moves the receipt into view.
- Status never relies on hue alone. Text and symbols accompany every color state.
- Reduced-motion freezes semantic animations and smooth scrolling. Forced-colors mode restores Canvas/CanvasText surfaces, explicit borders, Highlight selection, and visible focus.

## Neoblade design audit

Scope: `web/index.html`, `web/styles.css`, and `web/app.js`, Contribution Studio surface only. The audit is recorded here because the implementation card limits documentation changes to this file.

| Section | Score | Evidence |
| --- | ---: | --- |
| A. Tokens & Identity | 2/2 | Canonical deep backgrounds, cyan/gold/violet/red semantic accents, mono micro-labels, truth-safe written status, and 8–12 px operator geometry reuse the existing Neoblade token layer. |
| B. Cards & Components | 2/2 | Three `hapa-panel` operator lanes, status badges, standard buttons/inputs, claim sections, readouts, list selection, and a resident detail receipt follow the Card/component grammar. |
| C. Motion | 2/2 | Hover and selection use bounded token timings without layout shift; mobile selection scroll is semantic; reduced-motion switches behavior to immediate and global animations to one frame. |
| D. Operator Functionality | 2/2 | Selected context, complete claim authoring, privacy preflight, safe retry, ledger refresh, receipt inspection, honest states, and responsive/keyboard paths are functional rather than decorative. |
| E. Protocol Gates | 2/2 | Authenticated GET, advertised POST, CSRF, deterministic idempotency, recursive privacy denial, rights/candidate acknowledgement, and separate review authority are all enforced. |

Total: **10/10 — Grade A**.

## Verification

Focused automated gate:

```text
python3 -m unittest \
  tests.test_contribution_studio_ui \
  tests.test_ui_static \
  tests.test_library_graph_ui \
  tests.test_lesson_player_ui -v

33 tests passed
```

The Contribution Studio suite dynamically verifies canonical reconstruction, exact stable key reuse, edit-induced key change, recursive privacy denial, and the complete auth + GET + POST capability + CSRF + selected Card gate. Static checks cover the full form, proposal nesting, absence of lesson-state access and file inputs, honest ledger/receipt states, accessibility, responsive lanes, forced colors, reduced motion, and ephemeral browser custody.

Live browser verification uses the real protected local service and covers first propose plus unchanged replay, list de-duplication, receipt inspection, desktop layout, mobile layout, and console-error review. Evidence files are stored outside the repository:

- `contribution-studio-desktop-proposed-replay.png`
- `contribution-studio-mobile-receipt.png`

The live protected run recorded one private candidate and returned one ledger row after an unchanged second POST. The replay returned the original contribution ID, event ID, and digest with `receipt.idempotent: true`. A private-canary entry disabled the submit control and produced a written recursive-path warning; restoring clean text re-enabled it. Desktop geometry measured three contained `overflow: auto` lanes with no document-width overflow. The 390 × 844 mobile view also had no document-width overflow, moved the selected receipt into view, and kept the active bottom-navigation item visible. No warning or error originated from the local app; unrelated browser-extension messages were excluded by origin. The temporary state and loopback server were stopped after capture.

Final repository gate after browser capture:

```text
python3 -m unittest discover -s tests

173 tests passed
```
