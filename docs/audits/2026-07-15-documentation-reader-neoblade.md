# Documentation reader Neoblade audit

Date: 2026-07-15  
Scope: implementation, automated contract evidence, and live-browser verification for the Docs workspace  
Status: verified release pass with an explicit assistive-technology boundary

| Dimension | Score | Evidence |
| --- | ---: | --- |
| A · visual system | 2/2 | Canonical tokens, panels, focus treatment, density, and no new font/color system. |
| B · Hapa Card grammar | 2/2 | Manifest records render as typed mini Cards with explicit selected/idle state and master/detail provenance. |
| C · motion and state | 2/2 | Loading, empty, error, retry, selection, and digest failure are written states; responsive reveal honors reduced motion. |
| D · interaction quality | 2/2 | Search/category filter, counts, roving arrows/Home/End, Enter, `/` focus, and raw-source escape hatch. |
| E · truth and provenance | 2/2 | Closed allowlist, exact source/review/evidence/status/SHA-256, changed-byte rejection, and `textContent`-only Markdown. |

Score: **10/10 · Grade A**. Automated contract evidence is in `tests/test_documentation_ui.py` and `tests/test_documentation_suite.py`.

## Live-browser release evidence

An authenticated Chromium pass exercised the running local service rather than a static file. It verified 65 digest-checked reader records, initial and searched selection, two consecutive ArrowDown transitions with focus preserved, readable document content, a visible master/detail selection, and a console with no errors at 1440×1000. A second pass at 390×844 combined reduced-motion and forced-colors emulation; it verified focused reader reveal, no page-level horizontal overflow, and successful Operations guide rendering. The closed manifest separately includes all 111 documents, evidence records, media files, JSON schemas, and the JSON-LD context; the UI intentionally filters non-readable machine and image resources.

- Desktop capture: `screenshots/2026-07-15-documentation-reader-desktop.png`
- Narrow forced-colors capture: `screenshots/2026-07-15-documentation-reader-forced-colors-phone.png`

This evidence does not claim physical-device, screen-reader, or general WCAG conformance. Those remain explicit human release-review boundaries; browser emulation is evidence for the exercised states only.
