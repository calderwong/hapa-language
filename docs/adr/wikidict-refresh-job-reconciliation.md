# WikiDict refresh jobs: reconciliation checkpoint

The six-edition current dump plan is portable and read-only. The existing
`WikidictAcquisitionManager` owns legacy catalog fixture/Git-blob acquisition,
resumption, receipts and offline verification. A legacy acquisition receipt
does not prove a current dump worker ran or a current corpus was activated.

The retained native implementation (source commit
`25257d083f6944ccc1014db69fb8200dd138abf6`) owns a different layer: a private,
append-only operator job ledger for current dump `plan`, `fetch`, `build` and
`verify`. Preserve the single native lifecycle rather than introducing another
worker or making a second acquisition store.

| Native contract | Required behavior when integrating |
| --- | --- |
| Submission | Stable request identity; identical retry returns the earlier result; changed command is not an identical retry. A durable requested job survives interruption before queue acknowledgement. |
| Execution | Lease acquisition and renewals bind work to the current worker. Fetch/build require fresh capacity evidence. Results cannot acknowledge a replaced lease. |
| Interruption | On expired lease, append interrupted and recovered records without erasing previous records. Recovery requeues only; it does not repair staging or activate a corpus. |
| Cancellation | Running jobs persist cancellation before acknowledgement. An expired cancelling job resolves cancelled rather than silently requeueing. |
| Readback | Validate event digests, ancestry and per-job versions; expose the closed status projection, not raw private events. |

Three focused tests passed against the exact retained native commit in an
isolated checkout, using a fake backend and disposable state: expired-lease
recovery after restart, lease conflict plus stale capacity denial, and
completion replay plus tamper rejection. This is evidence for retaining that
implementation, not evidence that the integration branch runs native jobs.

Next: put the original job service behind an explicit backend interface when
the current dump acquisition boundary is ready. First use an isolated fake
backend, retaining the native ledger schema and recovery semantics; exercise
reopen, duplicate acknowledgement denial, no network and no activation.
Do not reuse the legacy acquisition manager as a substitute for actual current
dump fetch, custody, V3 closure or production activation. No live service or
personal job data is needed for this checkpoint.
