# ADR 0002 — Identity, signing, and origin custody

Status: accepted  
Date: 2026-07-14

## Context

Peers must verify transferred history and distinguish technical custody from semantic authority. Bearer tokens and database-local hashes are not portable identities or signatures.

## Decision

Use a persistent Ed25519 Hapa node identity through the Node sidecar. Store private key material outside Git with owner-only permissions. Derive `node_id` and `key_id` from the signing public key. Bind the signing key to each Hypercore feed key in a signed block-zero declaration. Chain canonical event digests and sign exportable events. Fail closed on public publication when signing is unavailable.

Private learner feeds remain local and non-exportable even though their integrity is chained. Identity recovery is explicit import/restore; silently generating a replacement identity creates a new origin.

## Consequences

Receivers can verify bytes, custody, and ancestry without trusting a central server. Key loss cannot be hidden. Signatures do not upgrade a claim's validation facet.
