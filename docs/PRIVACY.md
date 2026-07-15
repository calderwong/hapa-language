# Learner privacy and publication boundary

Status: enforced prototype policy  
Applies to: local runtime, API/CLI/UI adapters, backup, export, and peer publication

Hapa Language treats learner struggle as private evidence, not raw material for a
public knowledge graph. The runtime uses two physical SQLite files:
`private.sqlite3` for learner/local history and `public.sqlite3` for deliberately
shareable objects. A public contribution is always a new, minimized object. It
is never a visibility flag placed on a private attempt.

## Machine policy

| Privacy class | Physical ledger | Export class | Default peer behavior |
| --- | --- | --- | --- |
| `private_learner` | private | `never` or encrypted `private_backup` | denied |
| `private_media` | private | `never` or encrypted `private_backup` | denied |
| `private_note` | private | `never` or encrypted `private_backup` | denied |
| `local_private` | private | `never` or encrypted `private_backup` | denied |
| `public_knowledge` | public | `public_feed` | pending until acknowledged |
| `public_contribution` | public | `public_feed` | pending until acknowledged |
| `aggregate_research` | public | `consented_aggregate` | denied unless consent and cohort-safety facts are present |

The store rejects a privacy class in the wrong file. Public payloads are scanned
recursively for raw transcripts, raw attempts/audio/video, recordings,
hesitation patterns, mastery evidence, learner identifiers/profiles, private
notes, biometrics, sensitive attributes, and test canaries. Rejected envelopes
produce minimized quarantine facts and never enter trusted projections. Durable
proof that an observation was not omitted still requires custody of its source
basis and a pinned projection identity; a recomputed empty view alone is not
such proof.

Private events may remain unsigned when the Node identity sidecar is unavailable,
but they are still hash chained. Public events fail closed without a verified
Ed25519 signature. Public history is only `local-unacknowledged` after an
immutable publication intent; it becomes `acknowledged` only when a matching
feed receipt records the event ID and digest. SQLite status never substitutes for
that receipt.

## Data handling

- Raw attempts, transcripts, recordings, hesitation, private notes, learner
  profiles, mastery evidence, and review schedules stay local by default.
- Microphone/camera capture requires an explicit action and visible active state.
  Nothing is retained by default. Browser or operating-system speech services
  may be remote; the interface must report the capability it actually observes.
- A contribution preview must state audience, exact minimized payload, license,
  attributable or pseudonymous identity mode, and withdrawal limits before the
  publication intent is created.
- Consented research derivatives must be separately generated, exclude direct
  identifiers/raw attempts, state their sample boundary and uncertainty, and
  pass a cohort-safety check. Consent to learn is not consent to research.
- Logs, health responses, static assets, Git, and ordinary public exports never
  contain tokens, private learner content, recordings, or identity private keys.

## Retention, deletion, and withdrawal

Unpublished private material may be deleted under its retention policy. A
private-ledger custody receipt may retain a non-sensitive statement that a legal
or privacy action occurred; it must not preserve prohibited content.

Peer publication is not advertised as reversible deletion. Before publication,
the person is warned that acknowledged bytes may remain with earlier peers.
After publication, correction or withdrawal appends a retraction/tombstone,
removes the object from curated serving views, and withdraws media pointers or
keys where lawful and technically possible. Origin history is never silently
rewritten.

Artifact-lineage feeds are receipt-only. Their exact references commit to
artifact kind, ID, version, and digest without copying artifact content. A
retraction or withdrawal tombstone retains only its state, exact target, and the
fact `protected_payload_retained: false`; withdrawal extensions are forbidden.
All lineage v1 extensions—not only withdrawal extensions—are exactly empty, so
the extension-key channel is closed.
The withdrawal fact explicitly says replicated bytes may remain and media access
is withdrawn only where possible. The complete action/receipt/envelope is
recursively scanned for registered prohibited keys and test canaries. Identity
fields (`action_id`, actor, Card, Artifact, compensation, and presentation
section IDs) use an opaque ASCII-token grammar that rejects direct whitespace
prose. Lineage-v1 `actor_pseudonym`, `correlation_id`, and `causation_id` are
null-only, closing those arbitrary signed-string channels. Rejection records
retain only bounded facts and an observed-input SHA-256 fingerprint, never the
unsafe rejected body. Exact byte inputs are fingerprinted before classification;
parsed mappings can commit only to canonical object identity.

The resident workbench stores a newly created lineage action in the private
ledger with `export_class: never`. Only its already minimized, recursively
scanned receipt can cross the public boundary. Queueing that receipt produces a
signed public event plus an outbox intent and is labelled
`local_unacknowledged`; availability or an attempted network call is not an
acknowledgement. Only a verified immutable Hypercore receipt moves custody to
`acknowledged`. A deterministic receipt-derived event ID lets reads recover the
queued truth after an interrupted pointer update without exposing or copying
the private event.

Peer trust decisions are also local-private and non-exportable. They pin an
exact signing-key ID only. They do not bind actor aliases, feed labels, or
cultural authority, and a pulled replica remains observed peer material rather
than becoming a locally originated public event.

These are structural controls, not semantic privacy classification. The seven
scope lists are intentionally human-readable public publication channels, and
an opaque token can still encode a name, address, or other sensitive fact. No
syntactic scanner can infer whether otherwise allowed label text is semantically
private. Public identity tokens therefore require registry authority, and every
scope label requires explicit publication review before signing or append.

Private backups are separate from public export and must be owner-selected. The
prototype must not label a plaintext copy “encrypted.” Restore preserves the
private/public partition and verifies event chains before projections become
trusted.

## Authority and limitations

Signing proves custody of bytes, not the truth of a cultural claim. Consent does
not grant a reviewer community authority. A passing fixture proves this policy's
implemented boundary; it does not prove compliance with every jurisdiction or
the safety of a public multi-user deployment. Prototype 0.1 is a loopback,
single-local-operator boundary. Passing canary and prohibited-key scans does not
certify that allowed public label text is non-sensitive.

Stop ship if any private canary appears in a public feed/export/status/log/static
asset, if public history can bypass signature verification, or if the interface
claims publication without a matching acknowledgement receipt.
