# Hapa Language loopback API

Status: Prototype 0.1 bounded contract  
Default origin: `http://127.0.0.1:8893`

The API is an adapter over `HapaLanguageService`; it does not implement a second
set of domain transitions. It binds only to a literal loopback address. `/health`
is the sole unauthenticated capability response and is deliberately constant.
`/session/exchange` is an authentication bootstrap, not a capability endpoint.

## Authority and request contract

- API clients send `Authorization: Bearer <local authority>`.
- The same-origin browser exchanges a one-time bootstrap value at
  `POST /session/exchange`, receives an HttpOnly, SameSite=Strict cookie, and
  sends `X-Hapa-CSRF` plus the exact `Origin` on every unsafe method.
- Every stored mutation requires `Idempotency-Key` (1–128 letters, numbers,
  `.`, `_`, `:`, or `-`). Replaying the same operation/key returns the same event
  receipt with `idempotent: true`; reusing it for a different command is `409`.
- JSON bodies use `Content-Type: application/json`, are bounded to 512 KiB, and
  reject duplicate keys and non-finite numbers. Transfer-Encoding is rejected.
- Credentials are never accepted in the URL. Host and Origin must be the exact
  bound loopback origin. No CORS headers are emitted.

Success results contain `ok: true`. Denials use:

```json
{
  "ok": false,
  "error": {
    "code": "stable_machine_code",
    "message": "safe description",
    "status": 400
  }
}
```

## Route inventory

The machine-readable equivalent is `GET /v1/routes` and is also embedded in
`GET /capabilities` as `routes`.

| Method | Path | Authority | Stored mutation | Runtime status |
|---|---|---|---:|---|
| GET | `/health` | public | no | available |
| POST | `/session/exchange` | one-time bootstrap + exact Origin | session creation | available |
| GET | `/capabilities` | bearer or session | no | available |
| GET | `/v1/routes` | bearer or session | no | available |
| GET | `/v1/status` | bearer or session | no | available |
| GET | `/v1/readiness` | bearer or session | no | available |
| GET | `/v1/cards` | bearer or session | no | available |
| GET | `/v1/cards/{card}` | bearer or session | no | available |
| GET | `/v1/sources` | bearer or session | no | available |
| GET | `/v1/graph/{card}` | bearer or session | no | available |
| GET | `/v1/profile` | bearer or session | no | available, local-private |
| GET | `/v1/progress` | bearer or session | no | available, local-private |
| POST | `/v1/lessons/start` | bearer or session + CSRF | yes | available |
| POST | `/v1/lessons/step` | bearer or session + CSRF | yes | available |
| POST | `/v1/lessons/complete` | bearer or session + CSRF | yes | available |
| POST | `/v1/practice` | bearer or session + CSRF | yes | available |
| GET | `/v1/reviews` | bearer or session | no | available |
| GET | `/v1/contributions` | bearer or session | no | available, proposal-only |
| POST | `/v1/contributions/propose` | bearer or session + CSRF | yes | available |
| POST | `/v1/contributions/review` | bearer or session + CSRF | yes | available |
| GET | `/v1/events/verify` | bearer or session | no | available |
| GET | `/v1/interchange/export` | bearer or session | no | available |
| POST | `/v1/interchange/import/verify` | bearer or session + CSRF | no (`dry_run: true`) | available |
| GET | `/v1/sync/status` | bearer or session | no | unavailable until Hypercore adapter |
| GET | `/v1/backup/status` | bearer or session | no | unavailable until backup adapter |

`{card}` accepts a candidate code (`C01`), native UUID, or encoded global Card
ID. Compatibility aliases such as `/v1/learner/profile`, `/v1/export/jsonld`,
and singular `/v1/lesson/*` resolve to the same service operations; the table
above is the canonical contract.

## Mutation receipts and custody

Lesson, practice, and contribution commands append to the private SQLite event
chain and update disposable projections. A receipt names the immutable event:

```json
{
  "ok": true,
  "receipt": {
    "accepted": true,
    "digest": "sha256 digest",
    "event_id": "urn:hapa:language:event:...",
    "idempotent": false,
    "operation": "lesson.started",
    "partition": "private"
  },
  "lesson": {
    "status": "active",
    "truth_state": "candidate_not_accepted_for_teaching",
    "version": 1
  }
}
```

Practice evidence, learner progress, and review schedules remain private and
`export_class: never`. A contribution is a minimized proposal. Independent
review may produce `reviewed_candidate`; it never sets
`accepted_for_teaching`. Authors cannot accept their own proposals.

JSON-LD export is a read-only projection. Import currently supports verification
only and requires `dry_run: true`; it never mutates storage. Sync reports
`local-unacknowledged` and cannot report acknowledgement without a Hypercore
receipt. Backup status likewise remains `unavailable` until its adapter exists.

