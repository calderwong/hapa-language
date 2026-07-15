# C08 multimodal timeline

Status: truthful production skeleton and non-evidence interaction fixture implemented
Board card: `hlang-gesture-timeline`
Primary surface: Library → C08 → Multimodal timeline

## What the surface is

The C08 detail is a video-first multimodal record viewer. “Video-first” means
that a licensed natural recording is the anchor required for synchronized
observation. It does not mean the interface invents a video player when that
anchor is absent.

Production C08 currently has no licensed synchronized media. Its first region
therefore says video unavailable, names the missing license/source boundary,
and contains no `video` element, play control, duration, transcript, pose, or
timed annotation. The ten resident lanes remain visible as an annotation
skeleton so their absence is legible instead of silently collapsed.

## Four records, four versions

Raw media, annotation, derived pose, and timeline claims are independent
records. Each has its own Hapa identity, semantic version, lifecycle, and exact
version references:

| Record | Owns | Must not imply |
| --- | --- | --- |
| Raw media slot | artifact, media type, availability, playback, license, source | annotation or interpretation |
| Annotation set | parallel tiers, segment time bounds, per-tier and per-segment provenance | source ownership or derived pose |
| Derived pose | derived artifact state plus exact raw-media and annotation references | human observation or cultural meaning |
| Timeline claim set | claim IDs plus exact annotation reference | that a text claim is time-aligned |

Updating an annotation set does not mutate the version of its raw source. A new
pose extraction does not rewrite the observation record. A claim must point to
the exact annotation version it interprets. The validator rejects mismatched
references and reused identities.

The contract is `schemas/multimodal-timeline.schema.json`; normalization and
cross-record invariants live in `hapa_language/domain/multimodal.py`.

## Canonical annotation tiers

The contract requires this exact order, once each:

1. speech;
2. prosody;
3. hands;
4. head;
5. gaze;
6. face;
7. posture;
8. gesture phase;
9. hypothesized function; and
10. cultural interpretation.

Every tier carries provenance even when empty. Every returned segment carries
its own start/end milliseconds, value, source/actor/method state, truth state,
and optional bounded confidence. Preparation, stroke, hold, and retraction are
the only phase values in v1. Function and cultural interpretation remain
separate from observed movement because inference is not observation.

## Production C08 boundary

`data/multimodal/c08.json` is the production record. It is deliberately an
unavailable annotation skeleton:

- truth is `candidate_media_unavailable`;
- duration, artifact, media type, license, source, and playable state are
  absent or false;
- all ten tiers have `missing / unavailable_no_assertion` provenance and zero
  segments;
- captions and derived pose are unavailable;
- existing C08 text claims remain candidate and explicitly not time-aligned;
- no function, cultural interpretation, cultural timing, or pedagogical claim
  is derived.

The domain validator fails closed if production data adds a duration, media
metadata, playable state, timed segment, caption cue, pose artifact, or
non-missing tier provenance before a supported source path exists.

## Synthetic protocol fixture

`tests/fixtures/c08-synthetic-multimodal-timeline.json` exists only to exercise
overlap, lane layout, captions, version separation, and keyboard selection. It
has four seconds of arbitrary geometry and no media bytes. Its raw slot is
never playable, its claim set is empty, and its function and interpretation
lanes are empty on purpose.

The fixture is visibly labeled `synthetic_protocol_non_evidence` at the mode
switch, truth banner, media canvas, lane provenance, selected-segment text,
caption text, version ledger, and final boundary note. It cannot be accepted as
C08 evidence or used to infer speech, gesture timing, function, culture, or
learning progress.

Production is always the default. Selecting another Card resets the optional
fixture view to production.

## Signed-language boundary

Signed languages are languages. They are never gesture tiers.

The fixture includes an American Sign Language (`ase`) language record only to
exercise this type boundary; it contains no ASL content. The tier allowlist has
no `signed_language` member, and the validator emits an explicit type-boundary
error if one is attempted. Hand, face, gaze, posture, and other articulators in
a signed language do not turn that language into a stack of gesture metadata.

## Captions, keyboard, and responsive behavior

The production surface provides a textual unavailable state in place of
captions. The synthetic fixture has text cues describing protocol markers,
never purported speech. Selecting a marker updates a polite text status with
tier, start/end, label, and provenance.

Normal Tab navigation reaches each synthetic segment. Left/Right moves through
segments in time order; Home/End selects the first/last marker. Mode controls
are native buttons in a labeled radio group. Focus, selection, truth, and
unavailable states have written labels in addition to hue.

At wide widths, the resident inspector expands for the lane stack. Intermediate
and mobile layouts stack the stage, lane labels, tracks, and version rows
without horizontal page overflow. Reduced-motion removes timeline transitions.
Forced-colors supplies explicit borders and Highlight selection. The no-video,
missing-license, captions-unavailable, and derived-pose-unavailable paths are
first-class render states rather than errors hidden in developer tooling.

## Verification

`tests/test_multimodal_timeline.py` covers strict identities, versions,
references, time bounds, tier order, provenance, captions, signed-language
separation, production fail-closed behavior, and synthetic non-evidence.

`tests/test_gesture_timeline_ui.py` compares the browser geometry and version
ledger with the JSON records, uses a private-data canary against the production
projection, and checks the text, keyboard, responsive, reduced-motion,
forced-color, and degraded paths.

Live desktop and mobile evidence and exact gate totals are recorded in
`docs/audits/2026-07-15-c08-multimodal-release.md`.
