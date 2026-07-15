# Recommendation baseline audit — 2026-07-15

Evidence class: `verified_local_source`  
Reference: repository `HEAD` before the recommendation implementation

## Method

The baseline was inspected without changing history:

```sh
git grep -n -i recommendation HEAD -- \
  hapa_language web schemas tests data README.md \
  docs/ARCHITECTURE.md docs/API.md docs/CLI.md docs/PRODUCT_REQUIREMENTS.md
```

The scoped search returned no implementation or surface match.

## Baseline result

The repository already required an inspectable curriculum-priority vector, but
did not yet contain:

- a pure recommendation domain module or disclosed policy;
- a strict request/projection schema;
- one closed recommendation profile per bundled Card;
- an evidence-obligation-first ordering trace;
- a policy or preview API route;
- a policy or preview CLI command;
- a resident Today Why-this-next disclosure;
- parity, determinism, closure, privacy, or responsive UI tests for ranking.

There was therefore no locally verified way to prove that due review,
misconception repair, or evidence gaps outranked growth utility; no digest bound
a preview to policy/content/private snapshot; and no surface contract prevented
a browser from inventing a fallback mission.

## Required remediation gate

The release needed one shared deterministic core across service/API/CLI/browser,
strict catalog and history closure, explicit time and arithmetic, preview-only
nonmutation, private-field minimization, all twelve distinct factors, plural
known-language bridges, stable digests, and visual/accessibility proof.

This audit is a source baseline only. It makes no pedagogical or linguistic
truth claim.
