# Contributor and curator workflow

Status: current bounded workflow  
Reviewed: 2026-07-15

Contributions are proposals, not automatic teaching truth. Work from a clean branch, keep private learner material out of fixtures and public artifacts, preserve competing Claims, and disclose scope, provenance, rights, authority, and uncertainty.

## A safe change

1. Read [requirements](PRODUCT_REQUIREMENTS.md), [data and Card model](DATA_AND_CARD_MODEL.md), [governance](GOVERNANCE.md), and [security](SECURITY.md).
2. Add or revise immutable source, Card, Claim, graph, schema, or code records. Never overwrite dissent or reinterpret a signature as cultural authority.
3. Add tests at the core plus every changed public surface. Use synthetic data; private event-ledger values never enter snapshots, logs, URLs, or public sync payloads.
4. Run the focused tests, then the full commands in [testing](TESTING.md). Update documentation and regenerate its manifest when a contract or asset changes.
5. Submit the exact scope, evidence, limitations, test output, and migration or rollback impact for review.

## Curator decisions

Curators declare roles and scope; the application does not infer authority. Review cases target an immutable version, actions append with exact expected heads, and stale cases require explicit rebase or discard. Include, dissent, exclude, supersede, retract, and teaching-scope decisions remain attributable. A local curated projection is private, reversible, and not consensus.

Community or native-speaker review must disclose the variety, region, social context, interaction setting, and date it can support. One reviewer cannot validate a whole language or community. Rights clearance and pedagogical validation are separate gates.

