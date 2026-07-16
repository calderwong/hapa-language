# Automatic same-machine browser-session supersession audit

Date: 2026-07-15
Repository: `/Users/calderwong/Desktop/hapa-language`
Scope: browser-session bootstrap, launcher/lifecycle truth, and current release documentation
Status: verified local; full-suite, smoke, package, board, and live-browser evidence recorded below

## Precedence and outcome

This audit supersedes the **current browser-bootstrap behavior** described by
SP-02 and the manual-claim sections of the earlier
[security/privacy release audit](2026-07-15-security-privacy-release.md). The
earlier report remains immutable dated evidence of the condition and repair
observed during that review; it is not the current operating contract.

The current same-machine flow requires no code lookup or paste. `launch`,
`serve`, and their compatibility bootstrap commands return a clean loopback URL
and the non-secret facts
`browser_session_bootstrap: automatic_same_origin` and
`manual_bootstrap_required: false`. They do not generate or return browser
authority. On load, the first-party page automatically creates or resumes its
browser session.

## Current protocol

1. The service binds only to a literal loopback address and serves the UI from
   the same origin as the protected API.
2. The first-party page sends an empty-body `POST /session/bootstrap` with the
   exact Host and Origin, `Sec-Fetch-Site: same-origin`, and
   `X-Hapa-Bootstrap: first-party-ui-v1`.
3. If the request carries a valid existing session cookie with sufficient
   remaining lifetime, the authority manager resumes it and emits no new
   `Set-Cookie`. An expired, revoked, invalid, or near-expiry cookie is replaced
   automatically with a new signed session with a default 15-minute lifetime.
4. The response contains only `session_state`, `auth_method`, `expires_at`, and
   the CSRF value needed in the current page's memory. The signed session is an
   HttpOnly, SameSite=Strict cookie.
5. The page sends the exact Origin and `X-Hapa-CSRF` for unsafe requests. It
   makes one automatic reconnect and startup/load retry only when the failed
   response has HTTP `401` and the typed top-level pre-dispatch marker
   `stage: auth`. It exposes a visible Retry path for unavailable or repeated
   failure. Request/domain failures lack that marker, and unsafe mutations are
   never automatically replayed.

No bearer token, pasteable bootstrap value, cookie, session-signing key, or
CSRF value appears in a launcher result, runtime receipt, URL, static asset, or
public health response. A credential-shaped root query is discarded by a
clean-path redirect, other credential queries are rejected before routing, and
unsafe fragments are removed from history. None is used as authority.

## Security review

| Boundary | Current control | Bounded truth |
| --- | --- | --- |
| Network exposure | literal IPv4/IPv6 loopback bind; exact Host | no public-host or remote-service claim |
| Browser provenance | exact Origin, `Sec-Fetch-Site: same-origin`, first-party intent header, empty body | request metadata is not process identity |
| Session custody | signed HttpOnly, SameSite=Strict cookie; 15-minute default expiry | replacing the owner-only signing key invalidates cookies; no online rotation workflow is claimed |
| Mutation forgery | session plus exact Origin and page-memory CSRF | XSS/browser compromise remains outside the application control boundary |
| Secret channels | no browser bearer/bootstrap secret; clean URL and non-secret lifecycle JSON | the persistent API bearer and session-signing key remain owner-only local secrets |
| Recovery | resume a healthy cookie or rotate an invalid/expired/revoked/near-expiry session automatically; one retry only for typed pre-dispatch `401` + `stage: auth`; visible Retry | no replay after domain dispatch and no blanket replay of an interrupted unsafe mutation |

The protocol remains within the trusted single-local-operator model. A hostile
process running as the same operating-system account can originate loopback
requests and is not isolated by browser request metadata. This is an explicit
residual boundary, not an authentication claim. Non-loopback binding remains
disabled.

## Evidence reviewed

- implementation: `hapa_language/auth.py`, `hapa_language/api.py`,
  `hapa_language/lifecycle.py`, `hapa_language/cli.py`, and
  `hapa_language/service.py`;
- browser: `web/app.js`, `web/index.html`, and `web/styles.css`;
- focused gates: `tests/test_auth.py`, `tests/test_web_security.py`,
  `tests/test_verification_security.py`, `tests/test_lifecycle.py`, and
  `tests/test_security_release.py`;
- current contracts: `README.md`, `hapa-node.json`, API, CLI, Architecture,
  Security, Threat Register, Feature Parity, Packaging/Lifecycle, Connectivity,
  User Guide, and Release Evidence.

Executable verification commands and results:

```text
python3 -W error::ResourceWarning -m unittest tests.test_auth \
  tests.test_web_security tests.test_verification_security \
  tests.test_lifecycle tests.test_security_release -q

Ran 45 tests in 8.088s
OK

python3 -W error::ResourceWarning -m unittest discover -s tests -t . -q

Ran 568 tests in 154.891s
OK

python3 -m hapa_language --state-root <isolated-temporary-root> smoke

79 of 79 checks passed in 3.166s

python3 -W error::ResourceWarning -m unittest tests.test_documentation_suite \
  tests.test_documentation_ui tests.test_hapa_manifest tests.test_packaging -q

Ran 13 tests in 9.216s
OK
```

The implementation is committed at
`a92bf90546fc25ec6bac49cd8140dca7d0be1e21`. Live browser verification against
the relaunched managed server at `http://127.0.0.1:8893/` proved a clean URL,
automatic authentication, ten loaded Cards, no password/code field, a hidden
connection panel, successful reload, obsolete root-query cleanup, and zero
console errors. The browser tab was left open as the user-facing launch result.

The Hapa standards writeback is committed in the front door at
`cac0550677dafdc8b47718539c39a5865e5678e4`, Overwatch at
`2d1ef53b1581a7722df449f0a0ab6186d6851825`, the Wiki node record at
`7798081c1fd7f121640a5b5dea9f302243344310`, and Second Brain refresh support at
`fffc2d28b004dda7dbb2ca9baff28cca723ef5a8`. The Second Brain article was
refreshed, semantically re-indexed, retrieved without the obsolete bearer
injection wording, and registered through owner CLI lineage/telemetry paths.

Overwatch Card `hlang-auto-local-session` closed at sequence 338; its final
release verification is event `evt_1784162011249_cb93bf59` at sequence 339.
All 65 Cards are Done, dependency health is clean, and all seven board smoke
checks pass.
The documentation manifest and release digest sidecar are regenerated after
these current contracts and this audit are finalized.
