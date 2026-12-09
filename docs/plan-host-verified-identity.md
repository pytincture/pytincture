# Host-verified identity for live microapp workers (#443)

Status: approved 2026-12-08

Today every live microapp worker gets the host's session signing key, so any code running in a
worker can mint a platform session for any user. After this change the host verifies the browser
on every BFF call and sends the worker only the verified claims, over the private connection the
worker already authenticates with its per-worker token. Workers never receive the platform's
signing keys, its other secrets or its process environment. Browsers keep the same login and BFF
URLs, and standalone PyTincture apps keep their current login path. This is Stephen's design from
his comment on #443 (2026-12-08). It builds on #441.

## Today

- **Host proxy** (`pytincture/microapps/host.py`, BFF branch from about line 225):
  - It calls `authorize(scope, app_id)` and the optional `permissions`.
  - It forwards every header except hop-by-hop, `x-pytincture-*` and `x-forwarded-*`. Cookie,
    `Authorization`, `X-CSRF-Token` and `Origin` all reach the worker.
  - It adds `x-pytincture-worker` (the per-worker token), plus root, scheme, client and
    permissions.
  - It passes the worker's `Set-Cookie` headers through to the browser.
- **Worker** (`pytincture/microapps/worker.py`): `private()` checks `x-pytincture-worker` with
  `compare_digest` (404 without it), maps the `x-pytincture-*` headers into the scope, and strips
  them. The worker then runs the full backend, which reads the platform session cookie itself.
- **Manager** (`pytincture/microapps/manager.py`):
  - `__init__` (line 281) refuses authenticated workers without a shared `session_secret`.
  - `_start_worker` (line 386) sends `{**config.to_environ(), "BFF_LIMITS_LOWER_ONLY": "true"}`
    on stdin. That includes every secret field and the whole `environment` passthrough.
  - It starts the worker with no `env=`, so the worker also inherits the host's process
    environment.
- **How a classcall gets its user** (`pytincture/backend/app.py` about 4428-4456), in this order:
  1. `scope["pytincture.mcp_user"]`.
  2. `Authorization: Bearer`, checked by `_authenticate_bff_api_token` (1847).
  3. Methods allowed without sign-in.
  4. Otherwise `_resolve_auth` and `require_auth` (2459): the session from
     `RotatingSessionMiddleware` (`backend/middleware.py:50`), `_locally_validated_auth_session`
     (2403), and `_session_is_revoked` when Redis is on.

  After that come `_assert_application_audience` (1896), `_validate_bff_browser_request` and
  `_validate_csrf` (2581, 2525), the policies, and `cls(_user=user)`.
- **Other uses of `SAML_SECRET_KEY` in a worker:**
  - the BFF API token serializer (1821)
  - the replay client capsule (3027)
  - the isolated fairness HMAC (4391)
  - the SAML and OAuth handshakes, which live microapp routes never reach
- **Reference test:** `tests/test_live_microapps.py::test_platform_login_and_csrf_work_across_worker_boundary`
  signs in on the host and calls a versioned BFF route.

Must not change: standalone apps (`create_app` with no microapp host), the browser's URLs, BFF
`_user` and policy behaviour, and #441's sandbox and streaming paths.

## Decisions

- **D-1: Trust comes from an ASGI scope key, not a setting.**
  - Only `worker.py`'s `private()` wrapper sets `scope["pytincture.asserted_user"]`, and only after
    the worker token check. A client can't set scope keys.
  - The backend treats that key like `pytincture.mcp_user`: it skips cookie sessions and CSRF,
    and keeps audience, admission, policies and `_user`.
  - With no new setting, a standalone app can't be configured into trusting headers.
  - Cost if wrong: anything else that wraps the backend and sets that key is trusted. Only
    `worker.py` does. (Claude)
- **D-2: A PyTincture host verifies with its own session middleware.** By default
  `create_microapp_host` runs the base app's `RotatingSessionMiddleware`, with the same key,
  previous keys, cookie and ages, around the BFF proxy. Then it runs the same checks as
  `require_auth`: the local session checks, then revocation. Expiry, rotation, revocation and the
  sliding cookie therefore behave as they do now. A platform with its own login passes
  `identify=`, as Stephen asked ("an explicit way"). Cost if wrong: a second copy of the session
  rules. Instead, these are factored out of `app.py` and shared. (Claude)
- **D-3: The host checks CSRF and browser-request rules for cookie-authenticated writes.** It uses
  the same rules as `_validate_bff_browser_request` and `_validate_csrf`, against the verified
  session's `csrf_token`, before forwarding. The worker skips both for asserted users, as it does
  for MCP. (Stephen)
- **D-4: What the worker gets.**
  - `x-pytincture-identity` is JSON, at most 16 KiB:
    `{"app": app_id, "release": release_id, "auth": "session" | "api_token", "token_scope": ...,
    "user": {...}}`.
  - `user` holds exactly the keys `_build_auth_session_user` produces: email, name, picture,
    auth_type, roles, is_authenticated, session_version, application, the provider fields, saml,
    and the allowed extra claims.
  - It never carries `session_id`, `csrf_token` or the auth timestamps.
  - The worker refuses (403) an identity whose `app` or `release` isn't its own. (Stephen: "scoped
    to the target app and release")
- **D-5: No identity means none is sent.** The host doesn't know which methods allow anonymous
  calls; the worker does. A request with no verified identity is forwarded without one, and the
  worker's usual rule gives 401 for protected methods. `REQUIRE_PUBLIC_BFF_TOKEN` resolves to the
  asserted user. (Claude)
- **D-6: What the host strips.** Before forwarding, it removes `Cookie`, `Authorization`,
  `X-CSRF-Token`, `X-Pytincture-BFF-Token`, and every client-sent `x-pytincture-*` and
  `x-forwarded-*` header. It also drops the worker's `Set-Cookie` headers from the response. The
  host's middleware slides the session cookie itself. (Stephen, and Claude for `Set-Cookie`)
- **D-7: The host checks Bearer API tokens.** It uses the same rules as
  `_authenticate_bff_api_token`, for both session-scope and client-credentials tokens. It forwards
  them as `auth: "api_token"` with the token's scope, and the worker applies the scope limits as it
  does today. (Stephen)
- **D-8: What a worker starts with.**
  - **Settings:** an explicit allowlist of non-secret `PytinctureConfig` fields, listed in
    `pytincture/microapps/worker_config.py`, plus `BFF_LIMITS_LOWER_ONLY=true`, the sandbox
    settings, and the release's approved settings. It also gets `SAML_SECRET_KEY` set to a fresh
    random key per worker start, used only for its own tokens, capsules and fairness keys.
  - **Never sent:** `session_secret`, `previous_session_secrets`, the OAuth client secrets,
    `saml_providers`, the diagnostic token, the Redis token, and the `environment` passthrough.
  - **Process environment:** only `PATH`, `LANG`, `LC_ALL`, `TZ` and `TMPDIR` when set, plus the
    approved settings.

  (Stephen, and Claude for the lists)
- **D-9: Approved app settings come from the control plane.**
  - The trusted install path supplies them: `install(..., settings=None)`, and a `settings` field
    in an `EnvironmentMicroappManager` approved record.
  - They are stored with the release.
  - Names must match `[A-Z][A-Z0-9_]*` and can't be a `PytinctureConfig` env name. Values are
    strings, at most 64 KiB in total.
  - This is a breaking change: an app that read a setting from the host's environment now needs
    it approved. The changelog says so.

  (Claude, to raise with Stephen as Q-1)
- **D-10: The manager no longer requires a shared `session_secret`.** The host still needs one for
  its own login, and `create_app` enforces that as before. (follows from Stephen's design)
- **D-11: This builds on `spike/microapp-sandbox` (#441).** The host proxy and worker both changed
  there. This becomes its own PR, to merge after #441. Cost if wrong: if #441 changes again,
  this branch merges it in. (Claude)

## Open questions

Both asked on #443 on 2026-12-08:
https://github.com/pytincture/pytincture/issues/443#issuecomment-7525455598

- **Q-1 (Stephen):** Is D-9 (settings supplied at install, or in the approved record) what he
  meant by "approved app settings"? S-4 builds it that way. If not, only S-4's settings part
  changes.
- **Q-2 (Stephen):** Replay tokens on live microapp routes. Live routes appear not to support them
  today: `/_pytincture/state` isn't proxied, and the replay store is shared only through Redis.
  S-3 confirms which. If they work, the host consumes them. If not, workers force replay off and
  the docs say so. He decides whether live routes should support replay later.

## Steps

### [x] S-1: Workers accept a host-asserted identity
- Files:
  - `pytincture/microapps/worker.py`: factor out `private()` as
    `private_app(app, token, app_id, release_id)`.
  - `pytincture/microapps/manager.py`: add `app_id` and `release_id` to the worker payload.
  - `pytincture/backend/app.py`: the classcall user resolution, `_resolve_auth`, `_validate_csrf`,
    and `_validate_bff_browser_request`.
  - New `tests/test_host_asserted_identity.py`.
- Interfaces:
  - Header `x-pytincture-identity` (D-4), read only after the token check.
  - Scope keys `pytincture.asserted_user` and `pytincture.asserted_token_scope`.
  - The payload sent to the worker gains `app_id` and `release_id`.
- Values: identity header at most 16 KiB, otherwise 400. Wrong `app` or `release` gives 403.
- Check: `uv run --frozen python -m pytest -q tests/test_host_asserted_identity.py`, through
  `private_app` with a real `create_app` worker:
  - A valid identity reaches `_user` and the policies.
  - An identity without the token gives 404.
  - An identity for another app or release gives 403.
  - A public method works with and without an identity.
  - `REQUIRE_PUBLIC_BFF_TOKEN` accepts an asserted user.
  - A write with an asserted user and no CSRF token passes. The same write with no identity still
    needs CSRF.
  - Each test fails on the old code.
- Needs: nothing.
- Done 2026-12-08: `tests/test_host_asserted_identity.py` 16 passed, 5 runs in a row. With the old
  `app.py`, 5 fail. The rest test `private_app`, which the old worker didn't have. Full suite 1645
  passed. The policy check runs through a real `BFF_POLICY_HOOK_PATH` hook.

### [x] S-2: The host verifies the session, checks CSRF and forwards the identity
- Files:
  - `pytincture/microapps/host.py`.
  - `pytincture/backend/app.py`: factor the session checks into
    `verify_browser_session(request) -> dict | None`, used by `require_auth` and by the host.
  - `pytincture/microapps/__init__.py`.
- Interfaces:
  - `create_microapp_host(..., identify=None)`, where
    `identify(scope) -> dict | None | Awaitable`. The returned dict has `user`, `csrf_token`,
    `origin_checked`, and `via: "session" | "api_token"`.
  - With no `identify`, the PyTincture verifier from D-2 is built from `base_app`.
- Values: no identity on a write with a session, or a bad CSRF token, gives 403 from the host,
  never reaching the worker. Stripped headers are as in D-6.
- Check: a test with a real host, sign-in, and a versioned BFF route:
  - The user email and roles, and the `permissions` result, reach an ordinary call and a
    streaming call.
  - An expired session (absolute age, using test clock values) gives 401.
  - A revoked session gives 401, with the revocation store patched in.
  - A missing or wrong CSRF token on a write gives 403.
  - `authorize` returning false gives 403.
  - A forged `x-pytincture-identity` from the client is ignored.
  - The BFF response carries the host's refreshed session cookie and no `Set-Cookie` from the
    worker.
- Needs: S-1.
- Done 2026-12-08: `tests/test_live_microapp_identity.py` 9 passed, 5 runs in a row. With the old
  `host.py`, the sliding, expiry and revocation tests fail. The other six also pass on the old code
  while workers still hold the key, and S-5 reruns them after S-4. Full suite 1654 passed.

### [x] S-3: The host checks API tokens, and replay is settled
- Files: `host.py`, `app.py` (share the `_authenticate_bff_api_token` rules), and the S-2 tests.
- Interfaces: identity `auth: "api_token"` and `token_scope` (D-4, D-7).
- Values: a bad or expired token gives 401 from the host. A token for another application gives
  403.
- Check:
  - A session token and a client-credentials token both reach the worker, and their scope limits
    apply.
  - A tampered token is refused at the host.
  - Replay: a test with `ENABLE_BFF_REPLAY_TOKENS=true` shows whether a live call works today. The
    finding goes in "Decided while building", and the matching behaviour from Q-2 is built.
- Needs: S-2.
- Done 2026-12-08: `tests/test_live_microapp_identity.py` 13 passed, 5 runs in a row. With the
  S-2 code, the four new tests fail. Full suite 1658 passed. Replay finding in D-15.

### [x] S-4: Workers start without the platform's secrets
- Files:
  - `pytincture/microapps/manager.py`: `__init__`, `_start_worker`, `install`.
  - `pytincture/microapps/environment.py`: the approved record's `settings`.
  - New `pytincture/microapps/worker_config.py`.
  - The tests.
- Interfaces: `install(..., settings=None)` and the record field `settings` (D-9). The allowlist
  is the constant `WORKER_CONFIG_FIELDS`.
- Values: as in D-8 and D-9.
- Check: a test with test values for `session_secret`, two previous keys, an OAuth secret and a
  passthrough variable, all set in the host config and the host's process environment:
  - None of those values appears in the worker's stdin payload (captured) or in
    `/proc/<pid>/environ`.
  - Sign-in and a BFF call still work.
  - An approved setting reaches BFF code.
  - A capture worker records each forwarded request, and no `Cookie`, `Authorization` or
    `X-CSRF-Token` arrives.
- Needs: S-2 and S-3. Workers can't drop the key before the host does the verifying.
- Done 2026-12-08: `tests/test_live_microapp_worker_secrets.py` 16 passed, plus the approved-record
  test in `tests/test_environment_microapps.py`, 5 runs in a row. With the old manager, the
  secrets test fails: the session key was in the worker's `/proc/<pid>/environ`. The settings
  tests fail too. The capture test passes there, because the header stripping is S-2's. Full suite
  1675 passed.

### [x] S-5: Acceptance through an installed microapp
- Files: `tests/test_live_microapps.py`.
- Check: the full list from Stephen's comment, through the versioned BFF route of an installed
  sandboxed microapp:
  1. Sign in on the host. Make an ordinary call and a streaming call, and the user and
     permissions reach both. Restart the worker, and the same browser session works again.
  2. The rejection cases from S-2 and S-3, and a direct request to the worker without its token
     gives 404.
  3. The key checks from S-4.
  4. `uv run --frozen python -m pytest -q -p no:cacheprovider` passes, including the standalone
     login and BFF tests, and the new tests pass five times in a row.
- Needs: S-1 to S-4.
- Done 2026-12-08: `test_acceptance_a_sandboxed_microapp_gets_the_verified_user_and_no_secrets`
  in `tests/test_live_microapps.py`, with the rejection cases in `test_live_microapp_identity.py`
  and the secret checks in `test_live_microapp_worker_secrets.py`: 83 passed, 5 runs in a row. On
  #441's code it fails, because the worker reads the browser's own cookie (200, now 401). Full
  suite 1676 passed.

### [x] S-6: Docs and changelog
- Files: `docs/live-microapps.md`, `docs/environment-microapps.md`, `docs/authentication.md`,
  `CHANGELOG.md`.
- Values to document:
  - Workers no longer need or get the session secret.
  - `identify=`.
  - The approved `settings`, and that this is a breaking change.
  - API tokens are checked at the host.
  - Replay, as settled in S-3.

  The live-microapps section that says a shared `session_secret` is required gets replaced.
- Check: `grep -n "shared .session_secret" docs/` finds nothing, and the docs build or contract
  tests pass in the full suite.
- Needs: S-1 to S-5.
- Done 2026-12-08: `docs/live-microapps.md` (identify, what the proxy forwards, settings and
  what workers get, the breaking change, replay, the sandbox `environment` grant),
  `docs/environment-microapps.md` (the record's `settings`), `docs/authentication.md`, and a
  breaking entry in `CHANGELOG.md`. The grep for a shared `session_secret` finds nothing outside this plan.
  Full suite 1676 passed.
## Likely failures

1. **The session stops sliding on microapp-only activity**, because the worker used to re-sign
   the cookie. The host's middleware re-signs it instead (D-2). The S-2 check looks for the
   refreshed cookie on a BFF response.
2. **A worker's own session cookie overwrites the host's.** The host drops the worker's
   `Set-Cookie` (D-6). Checked in S-2.
3. **An app relied on a host environment variable** and loses it after S-4. The changelog and docs
   say so. S-4 checks that an approved setting arrives.
4. **A streaming call in a sandboxed child loses `_user`**, because the asserted user must survive
   `IsolatedBFFInvocation`. Checked by S-5 item 1.
5. **The fairness key changes when a worker restarts**, because the per-worker key is random. It
   only pseudonymizes the per-user slot key, so a restart only resets the counts. Nothing to
   check.

## Not doing

- Distributed revocation without Redis. `revoke_session` stays a no-op without it, as on `main`.
- Per-app containers, and moving workers to another machine.
- Changing standalone apps' auth, or how the SAML and OAuth logins work.
- Renaming existing docs content outside the sections this changes.

## Decided while building
- **D-12: A base app that isn't a PyTincture app, with no `identify`, forwards no identity.**
  Such hosts, like the browser e2e fixture's plain FastAPI base, have no PyTincture session to
  check. Their workers keep the anonymous behaviour they have today. Cost if wrong: such a host
  with login-enabled workers gets 401s until it passes `identify`, which fails safe.
- **D-13: An identity over 16 KiB is refused with 431 at the host,** not truncated. A user with
  that many claims is a configuration problem, and a partial identity would be wrong.
- **D-14: The host returns its check failures as JSON `{"detail": ...}` with the backend's
  status,** so a microapp sees the same 401, 403 and 415 responses as a standalone BFF call.

- **D-15: Replay finding (Q-2): live routes have never supported request proofs.** With
  `ENABLE_BFF_REPLAY_TOKENS=true`, every signed-in live call was refused with 409 before this branch.
  The microapp stubs never get tokens, because `/_pytincture/state` isn't proxied. So, as Q-2 said
  for this case, workers don't ask for proofs from a host-verified caller
  (`_validate_bff_replay_token` returns early). The docs say so in S-6. Cost if wrong: a deployment
  relying on replay protection gets none on live routes, where today it gets no working calls. If
  Stephen wants replay there, the host proxies `/_pytincture/state` and consumes the proofs.
- **D-16: The identity for an API token carries `token.scope`, and for a client-credentials token
  `token.api_client` with only `client_id`, `application` and `grants`,** never the secret hash or
  revision. The worker sets the same scope keys `_authenticate_bff_api_token` sets, so classcall's
  scope and grant checks run unchanged. (D-4 named a flat `token_scope` field. This nests it so
  the client's grants travel too.)
- **D-17: Six framework settings that aren't config fields still reach workers:**
  `ALLOWED_NOAUTH_CLASSCALLS`, `BFF_POLICY_HOOK_PATH`, `BFF_DOCS_PATH`, `BFF_DOCS_TITLE`,
  `PYTINCTURE_BROWSER_FILES` and `PYTINCTURE_PUBLIC_ASSET_PATHS` (`WORKER_PASSTHROUGH`). D-8 drops
  the `environment` passthrough, but without these, public methods and `@bff_policy` stop working
  in workers. The rest of it, such as password hashes, user lists and `ALLOWED_EMAILS`, stays at
  the host. Cost if wrong: one of the six is set to something secret, which none of them is meant
  to hold.
- **D-18: Approved settings reach sandboxed BFF code without a separate sandbox grant.** The
  manager adds their names to the worker's sandbox `environment`, after the undeclared-grant check.
  The control plane approved them for this release, so a second approval would only get in the way.
- **D-19: Settings are part of the release id when present,** so new values start a new worker
  instead of being refused as a conflict. Releases without settings keep the ids they had.
  Reserved names (D-9's "not a config env name") also cover the framework's other variables, the
  process ones (`PATH`, `HOME` and the like), and the prefixes `PYTINCTURE_`, `PYTHON`, `LD_`,
  `SAML_`, `AUTH_` and `BFF_`.
- **D-20: A worker's login flags are derived, not copied.** `ENABLE_USER_LOGIN` is on when the host
  signs anyone in, so protected methods still need a caller. `ENABLE_DEV_EMAIL_LOGIN` is on only for
  a development-only host, so the worker keeps the same loopback rules. Provider flags stay off,
  because the worker never signs anyone in. Every `PytinctureConfig` field is listed as sent or
  withheld, and a test fails when a new field is neither.

- **D-21: A sandbox `environment` grant now reaches only approved settings,** because a worker's
  environment holds nothing else of the host's. The docs say a variable an app needs is approved
  as a setting. Cost if wrong: an app granted a host variable through `sandbox_policy` loses it
  until the variable is approved as a setting, which the changelog's breaking entry covers.
- **D-22: `tls_hybrid` (#446) is withheld from workers.** Workers serve plain HTTP on loopback and
  the host owns TLS. The sent-or-withheld guard test caught it when `main` was merged in after #446.
- **D-23: A wrapped PyTincture base app is passed as `pytincture_app=`** (Stephen's review on
  #449). Middleware around the base app hides its `state`, so the host found no verifier and
  forwarded every call without an identity: 401 where `main` gave 200. With `pytincture_app`, the
  host verifies with that app's verifier and session key, and sets the environment catalog state on
  it, where its pages read it. It can't be combined with `identify`. A host with neither logs a
  warning, since its workers see only anonymous callers. Not chosen: walking `.app` attributes to
  find the app, because wrappers don't all expose one. Cost if wrong: one more argument to pass.
