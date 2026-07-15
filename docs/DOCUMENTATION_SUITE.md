# Documentation suite and audience map

Status: current application contract  
Reviewed: 2026-07-15

Hapa Language ships the same documentation from a source checkout and an installed wheel. The Docs workspace reads a closed, digest-verified manifest at `/docs/manifest.json`; it never discovers arbitrary filesystem files. Every record names its category, status, source path, SHA-256 digest, review date, and evidence class. A missing, changed, or unlisted asset fails closed.

## Start by role

- Learner or evaluator: [user guide](USER_GUIDE.md), [documentation index](README.md), [privacy](PRIVACY.md), and [limitations](LIMITATIONS.md).
- Contributor: [contributor workflow](CONTRIBUTING.md), [source review](SOURCE_REVIEW.md), and [Contribution Studio](CONTRIBUTION_STUDIO_UI.md).
- Curator: [curator guide](CURATOR_GUIDE.md), [governance](GOVERNANCE.md), and [content audit](CONTENT_AUDIT.md).
- Developer: [architecture](ARCHITECTURE.md), [data and Card model](DATA_AND_CARD_MODEL.md), and [testing](TESTING.md).
- Integrator or operator: [API](API.md), [CLI](CLI.md), [operations](OPERATIONS.md), and [security](SECURITY.md).

## Contract versus evidence

`current` documents state present contracts. `reference` entries are machine schemas. `historical_evidence` entries record a dated observation and must not be read as a perpetual claim. The reader displays these labels in text; color is never the only status signal.

To change a contract, update the document and relevant tests, run `python3 scripts/build_documentation_manifest.py`, review the digest change, update `package-assets.txt` for any new asset, and run the documentation and packaging tests. The manifest is generated deterministically but remains a reviewed release artifact.
