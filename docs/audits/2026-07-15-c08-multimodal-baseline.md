# Hapa Design Audit — C08 multimodal Card detail baseline (2026-07-15)

Auditor: Codex `/root/ui_shell`
Standard: `HAPA_DESIGN_SYSTEM.md` v1.3
Scope: C08 Card detail and video-first annotation timeline
Entry files: `web/index.html`, `web/app.js`, `web/styles.css`

This immutable baseline records the `HEAD` surface before the
`hlang-gesture-timeline` pass.

## Scorecard

| Surface | A | B | C | D | E | Total | Grade |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | --- |
| C08 multimodal Card detail | 1 | 1 | 0 | 1 | 1 | 4/10 | C |

## Findings

- [P0] The generic overview has no video-first unavailable-media stage, so C08
  cannot make “no licensed playable source” visually primary. Evidence:
  `web/app.js:1530`.
- [P0] Raw media, annotation, derived pose, and claim records are not displayed
  as independently versioned provenance objects. Evidence: `web/app.js:1530`.
- [P0] Speech, prosody, hands, head, gaze, face, posture, phase, function, and
  interpretation have no time-bound parallel lanes or per-tier truth state.
  Evidence: `web/index.html:268`.
- [P0] The Card inspector has no caption surface or keyboard-operable timeline.
  Evidence: `web/index.html:268`.
- [P1] Missing-license, no-video, synthetic-non-evidence, and signed-language
  type boundaries are not expressed within Card detail. Evidence:
  `web/app.js:1530`.

## Facelift recommendations

1. Add a media-hued C08 Card-detail tab whose first resident region is a
   truthful unavailable-video stage, never an invented player.
2. Add a strict, independently versioned multimodal record contract and render
   its provenance beside parallel time lanes.
3. Keep production annotations empty until licensed media exists; offer only a
   clearly labeled synthetic protocol fixture for interaction demonstration.
4. Add captions/status copy, arrow/Home/End segment navigation, narrow-screen
   reveal, reduced motion, forced colors, and explicit signed-language
   separation.
