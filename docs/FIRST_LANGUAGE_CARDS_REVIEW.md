# First Language Cards — pilot review edition

Status: implemented editorial preview, not a teaching release. Updated: 2026-09-20.

## Review now

Open `/review-edition` on the running Hapa Language origin (default
`http://127.0.0.1:8893/review-edition`), or choose **Review first pilots** in
the app header. The dedicated page does not require learner onboarding.

| Draft | Scope | Proposed lesson |
| --- | --- | --- |
| P01 — Casino: same letters, different scene | Italian → English, written/context first | Notice the disorder sense, preserve gambling overlap, distinguish stress/accent and register, repair a bad translation |
| P02 — 恋の予感: romance on the horizon | Japanese → English, romantic narrative scope | Compare anticipation with immediate love, preserve uncertainty, compare paraphrases without claiming cultural exclusivity |

Each offers four prompts with optional answer reveals, sourced claims,
counterevidence, a proposed assessment rubric, translation illustration,
editorial priority vectors, release gaps and questions for Calder. Examples
are explicitly authored teaching scenarios, not fabricated corpus citations.
Seven source records were consulted manually. No bulk detector output or
source-byte custody is claimed. The Japanese pilot does **not** endorse the
internet claim of inevitable love at first meeting.

Feedback choices are keep/revise/drop/undecided, not teaching approval. Notes
remain in page memory, survive switching between the two drafts, and are lost
on reload/close unless explicitly downloaded. The download binds draft ID,
revision and exact source-file SHA-256. It may contain private material: do
not put it in the Wiki, board, Second Brain or public Card plane. Alternatively,
send P01/P02 feedback in the conversation. There is no feedback-import endpoint
or server persistence yet, and no identity verification of the exported note.

## Shared core and truth boundary

- API: authenticated `GET /v1/review-edition`.
- CLI: `python3 -m hapa_language review-edition`.
- UI: `/review-edition`, same-origin automatic session, read-only API.
- Core: `hapa_language/review_edition.py`; two versioned files in
  `data/review-edition/`; package assets include both.

These are **editorial drafts, not forged Hapa Cards**. The closed C01–C10
catalog, C09 identity/version, Today recommendations, learner ledger, XP,
public outbox, source corpus and Card-plane export remain unchanged. No
Hypercore key, reviewer identity, teaching approval or Overwind receipt is
invented. The preview does not call or weaken the existing governed forge.

The two stable draft IDs are `hapa-language:editorial-pilot:casino-context`
and `hapa-language:editorial-pilot:koi-no-yokan`. P01 references C09 as a
proposed companion/revision, not a replacement. A future forge must preserve
these links and review provenance while allocating a real per-Card core.

Priority uses the proposed teaching weights from
[the first-release plan](FIRST_LANGUAGE_CARDS_PLAN.md). Factor values are
editorial estimates, not measured quality or calibrated confidence. Unknown
information loss in P02 remains null: its possible contribution produces an
interval, never a zero or renormalized point score. Eligibility remains false
regardless of priority. The page preserves pilot order, not a measured ranking.

## Baseline reconciliation and bounded execution

Source selection: Desktop `d057882` (prior plan) after `bad1b36`; development
checkout `7d2eae1`; integrated source/capacity/toolchain checkout `c9e00c1`.
The development checkout already has `card_forge.py`, discovery, taxonomy,
evidence, ranking and calibration code. Its forge explicitly needs reviewed
evidence and calibrated pair confidence. None is copied, merged or weakened
for this preview. Production extraction/activation is not part of this change.
Existing uncommitted legacy corpus work is preserved.

Pilot cost boundary: two user-nominated candidates, seven manually inspected
source records, no full dumps, model jobs, audio generation or external writes.
Coverage is English/Italian/Japanese only, zero independently reviewed Cards,
zero validated sound-led contrasts. Twelve reviewed Cards, six-language
coverage and non-English relations remain target criteria, not delivered facts.

The corpus snapshot evidence remains the staged 2026-07-01 WikiDict receipt
described in the plan; it cannot prove lexical absence. These drafts use
public reference research, not a claim that that graph generated the content.

## Next execution steps

1. Capture Calder's editorial feedback, bound to the exact draft revisions.
   Keep raw feedback private; record only sanitized decisions in task evidence.
2. Complete bounded source locks and rights review, independent usage contexts,
   bilingual/curator review, and the first-wave contracts. Reject or reframe
   either candidate if evidence contradicts its proposed lesson.
3. Evaluate translations and residuals; obtain attested pronunciation before
   turning P01 into a sound-led lesson. Do not conflate human editorial interest
   with linguistic verification.
4. Use the governed forge and real per-Card custody; then integrate accepted
   lessons into the existing player and private target-language assessment.
5. Expand the reviewed deck toward twelve, including Chinese, Vietnamese,
   Korean, non-English pairs and sound-led contrasts; evaluate novel transfer
   and delayed retention before release claims.

See board tasks `hlang-real-lesson-slice-contract`,
`hlang-real-lesson-slice-bilingual-review`, `hlang-first-wave-card-custody`,
`hlang-first-wave-twelve-card-deck` and `hlang-first-wave-release`.
The three existing infrastructure WIP tasks are not silently reassigned,
closed or promoted by this user-directed preview work.

## Maintenance and verification

Do not rewrite a reviewed revision file. Add `pilot-NN.r2.json` for a material
revision, preserve the stable draft ID, link its predecessor digest in a
versioned successor schema/history, and retain the old file. The current v1
validator only accepts the initial authored event: extend it deliberately,
with tests, before supporting later review/revision events. Never fabricate
an attributed review. Feedback on an old digest must not silently apply to
new content.

Update the owning guide, assets, digest-verified documentation manifest,
Wiki node/plan and Second Brain retrieval note with each material change;
append board evidence or a typed deferred writeback. Tests cover core/CLI/API
parity, authorization, evidence links, prohibited authority escalation,
unsafe source URLs, missing/symlinked files, priority uncertainty and safe UI
text rendering. UI review must verify desktop and narrow-screen selection,
reveal controls and feedback isolation. Test success is software evidence,
not proof of linguistic accuracy or teaching effectiveness.
