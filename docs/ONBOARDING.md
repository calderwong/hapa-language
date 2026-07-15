# First-run onboarding contract

Status: implemented for Prototype 0.1  
Reviewed: 2026-07-15  
UI entry: `web/index.html` · client: `web/app.js` · private core: `hapa_language/service.py`

## Outcome

An authorized browser with no completed local profile enters a five-step Neoblade operator flow before the mission workspace:

1. Select multiple known languages or add a language, variety, or community name. The stored list has no `primary_language`, `source_language`, or pivot field.
2. Select one or more learning goals. Goals prioritize later mission choices; they are not claims about ability or mastery.
3. Review and acknowledge fixed privacy defaults: private local learner history, no raw-attempt export, and separate explicit consent for any public contribution.
4. Choose safe reminder preferences for optional voice and peer sync. Standing onboarding grants remain unavailable. Voice may request browser capability for one explicit attempt later, and peer-runtime availability is reported independently.
5. Review the complete profile, move back to revise any step, and explicitly finish.

Existing profiles return `onboarding_complete: true` from the protected profile endpoint and bypass the flow. An empty profile, unauthorized session, offline service, and request failure remain distinct visible states.

## Persistence and authority

The browser holds draft choices only in page memory. It does not use `localStorage`, `sessionStorage`, IndexedDB, cookies, URL credentials, or static tokens. Nothing persists until the final protected mutation succeeds.

| Route | Purpose | Custody |
| --- | --- | --- |
| `GET /v1/profile` | Read completion, preferences, and effective consent facts | Protected, no-store |
| `POST /v1/profile/onboarding` | Append the initial profile projection | CSRF/bearer protected, idempotent, `local_private`, export `never` |
| `POST /v1/profile/consent` | Append one purpose-specific revocation | CSRF/bearer protected, idempotent, `local_private`, export `never` |

The onboarding mutation validates non-empty unique known languages, supported goals, a positive privacy-boundary acknowledgement, and bounded reminder preferences. Reusing an idempotency key with the same request returns the original receipt; using a different key after completion returns `profile_exists` rather than overwriting the first-run record.

Voice capture and peer sync are separate consent projections. Revoking one appends only that purpose's event and never changes the other. Standing onboarding grants fail with `capability_unavailable`; later per-attempt browser permission or runtime availability does not rewrite that fact. A reminder preference such as `ask_if_available` is not consent, device permission, publication, or sync acknowledgement.

## Truth and privacy defaults

- Learner profile and consent events live only in the private ledger and use export class `never`.
- Raw attempts, transcripts, audio, video, hesitation, confidence, and mastery evidence remain private by default.
- Public contribution, aggregate research, microphone capture, and peer publication each require their own later scope and authority; completing onboarding grants none of them.
- `local_only` never means synchronized, and `ask_if_available` never means an acknowledged Hypercore transfer.
- The UI does not assign rank, fluency, mastery, rarity, or XP from onboarding choices.

## Interaction and accessibility

Back, Next, Review, and Finish are native buttons. Each step moves focus to its legend, invalid steps expose a focused written error, and Escape returns focus to the current step heading without dismissing required setup. Progress uses text and `aria-current`, not hue alone. The console collapses to one-column choices and a sticky action rail on small screens, honors reduced motion, and preserves boundaries and selection under forced colors.

## Validation evidence

- `tests/test_onboarding_api.py` covers empty/existing profile behavior, event-backed idempotency, no-pivot language storage, private custody, required inputs, default-deny unavailable grants, and independent revocations.
- `tests/test_onboarding_static.py` covers all five steps, plural language/goal controls, privacy copy, disabled unavailable grants, exact protected routes, idempotency headers, bypass logic, operational states, responsive CSS, reduced motion, forced colors, and absence of browser persistence.
- `tests/test_ui_static.py` continues to enforce CSP-compatible local assets, landmarks, live regions, text-only rendering, and no browser token storage for the full shell.

## Design audit addendum

The onboarding surface scores A (10/10) against Hapa Neoblade v1.3: canonical tokens and notch panels (A), card/control grammar with written state redundancy (B), semantic transitions with motion fallbacks (C), useful first-run operator flow with validation/recovery (D), and API/UI truth parity with private event custody (E). No open static P0–P3 design violations were found. A final packaged release pass should still exercise narrow and forced-color viewports in a real browser.
