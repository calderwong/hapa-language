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
are retained in an immutable quarantine and never enter trusted projections.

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

Private backups are separate from public export and must be owner-selected. The
prototype must not label a plaintext copy “encrypted.” Restore preserves the
private/public partition and verifies event chains before projections become
trusted.

## Authority and limitations

Signing proves custody of bytes, not the truth of a cultural claim. Consent does
not grant a reviewer community authority. A passing fixture proves this policy's
implemented boundary; it does not prove compliance with every jurisdiction or
the safety of a public multi-user deployment. Prototype 0.1 is a loopback,
single-local-operator boundary.

Stop ship if any private canary appears in a public feed/export/status/log/static
asset, if public history can bypass signature verification, or if the interface
claims publication without a matching acknowledgement receipt.

