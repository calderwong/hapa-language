# Hapa Design Audit — C08 multimodal timeline release (2026-07-15)

Auditor: Codex `/root/ui_shell`
Standard: `HAPA_DESIGN_SYSTEM.md` v1.3 plus Card Detail and Timeline references
Board card: `hlang-gesture-timeline`
Scope: C08 video-first detail, annotation contract, and synthetic protocol fixture

## Result

C08 now has a media-hued, resident multimodal dossier whose first content
anchor is the truth about its source: licensed natural synchronized video is
unavailable. Production renders no player, duration, transcript, pose, timed
bar, or derived cultural assertion. The exact ten annotation tiers remain
visible as empty no-assertion lanes.

An optional synthetic protocol fixture demonstrates parallel overlap,
captions, phase geometry, independent versions, and keyboard navigation. It is
labeled non-evidence throughout and cannot carry function, interpretation, or
claims.

| Surface | A | B | C | D | E | Total | Grade |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | --- |
| C08 multimodal Card detail | 2 | 2 | 2 | 2 | 2 | 10/10 | A |

The immutable baseline is
`docs/audits/2026-07-15-c08-multimodal-baseline.md` (4/10). The release closes
all five findings with a truthful video-first unavailable state, independent
record ledger, exact tier stack, caption/status equivalent, full keyboard
paths, and explicit license/synthetic/signed-language boundaries.

## Contract and truth checks

- `schemas/multimodal-timeline.schema.json` and
  `hapa_language/domain/multimodal.py` require distinct identities and exact
  version references for raw media, annotations, derived pose, and claims.
- Production C08 is `candidate_media_unavailable`: duration, media metadata,
  artifact, license, source, playback, captions, pose, and timed annotations
  fail closed. Its existing text claims remain candidate, not accepted for
  teaching, and not time-aligned.
- Every tier carries provenance. Returned segments require ordered
  millisecond bounds inside the record duration, their own provenance, and
  bounded confidence when supplied. IDs are unique across the tier stack.
- The synthetic fixture has no media bytes, an empty claim layer, empty
  function and interpretation lanes, non-evidence tier/segment/caption/pose
  provenance, and four deliberately different record versions.
- The browser projection matches fixture marker IDs and bounds exactly. A
  private-media canary confirms unrelated raw/transcript fields do not enter
  the production render model.
- American Sign Language appears only as a fixture language-record type
  example. `signed_language` is not a tier and is explicitly rejected by the
  validator.

## Live browser audit

A disposable private-local profile opened C08 through the protected Library
surface. Its generated state and one-time browser authority were deleted after
the audit.

### Desktop — 1440 × 1000

- Production made “licensed video unavailable” primary, exposed no play
  control, and paired the empty canvas with license, timing, caption, pose, and
  claim boundaries.
- Synthetic mode drew overlapping speech, prosody, hands, head, gaze, face,
  posture, and phase lanes against a four-second scale. Function and cultural
  interpretation remained visibly empty.
- Selecting a segment updated the textual tier/time/provenance status and its
  non-evidence caption. Home/End moved to the first/last marker; the focused
  interaction gate covers the matching Left/Right temporal path.
- Artifacts: `c08-multimodal-production-desktop.jpg` and
  `c08-multimodal-synthetic-desktop.jpg`.

### Mobile — 390 × 844 target viewport; 379 × 820 captured content

- The resident inspector, mode controls, truth banner, 16:9 unavailable/media
  canvas, tier labels, tracks, and version rows stacked into one contained
  column.
- Production retained the missing-license/no-video state. Synthetic stage and
  lane captures kept text and controls within the narrow surface without
  collapsing provenance into color.
- Artifacts: `c08-multimodal-production-mobile.jpg`,
  `c08-multimodal-synthetic-mobile.jpg`, and
  `c08-multimodal-synthetic-mobile-lanes.jpg`.

Arrow-key mode switching was also exercised in both directions. The current
application origin emitted zero browser console entries; unrelated extension
warnings were excluded by URL. The viewport override was reset and browser
tabs were finalized.

## Automated gates

```text
python3 -m unittest discover -s tests -p 'test*.py'
Ran 283 tests in 58.489s — OK

python3 -m unittest \
  tests.test_multimodal_timeline tests.test_gesture_timeline_ui \
  tests.test_library_graph_ui tests.test_ui_static tests.test_web_security \
  tests.test_golden_fixtures tests.test_content tests.test_portfolio_ui
Ran 48 tests in 4.723s — OK

node --check web/app.js
python3 -m py_compile hapa_language/domain/multimodal.py
python3 -m json.tool schemas/multimodal-timeline.schema.json
git diff --check
OK
```

## Release files

- `hapa_language/domain/multimodal.py`
- `schemas/multimodal-timeline.schema.json`
- `data/multimodal/c08.json`
- `tests/fixtures/c08-synthetic-multimodal-timeline.json`
- `web/index.html`
- `web/app.js`
- `web/styles.css`
- `tests/test_multimodal_timeline.py`
- `tests/test_gesture_timeline_ui.py`
- `docs/GESTURE_TIMELINE.md`
- `docs/audits/2026-07-15-c08-multimodal-baseline.md`
- `docs/audits/2026-07-15-c08-multimodal-release.md`

## Honest residuals

There is still no licensed natural C08 video, synchronized speech, reviewable
time alignment, caption/transcript source, pose extraction, or time-bound
cultural interpretation. The production timeline is therefore intentionally
empty and C08 remains candidate-only. The synthetic geometry proves protocol
and interaction behavior, never language content, cultural timing, or
pedagogical value.
