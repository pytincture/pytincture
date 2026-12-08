# `@bff_limits` phase 2: per-method upload limits (#428)

Status: approved 2026-12-07

Phase 1 (#429) made result, request-shape, timeout and stream limits declarable.
Uploads weren't, because the BFF body is read before the server knows who is
calling or which method they want. So raising the byte limit there would let
anyone send the bigger body. This adds two declarable limits, the request byte
limit and the upload timeout. A method that raises either one is checked
(sign-in, application, CSRF, replay token, `@bff_policy` and the policy hook)
*before* its body is read, as decided on #428 on 2026-12-07. Phase 1's other
decision from that day is here too: when a host lowers a limit below what an installed
microapp declared, the manager's error names the app, the method and the setting.

## Today
- `pytincture/backend/app.py` `_admit_bff_call` (the route dependency) calls
  `_buffer_bff_request_body` before taking an execution slot. Buffering holds
  the ingress gates (`BFF_REQUEST_INGRESS_MAX_QUEUE`, per-peer concurrency), checks
  `Content-Length` and the received bytes against `BFF_REQUEST_MAX_BYTES` (8 MiB),
  and stops at `BFF_REQUEST_INGRESS_TIMEOUT_SECONDS` (10 s).
  `RequestBodyLimitMiddleware` caps every request at `MAX_REQUEST_BODY_BYTES`
  (16 MiB) before routing.
- `class_call` then runs, in order:
  1. authentication (session, bearer token, MCP, or no-auth);
  2. operation lookup (`_registered_bff_operation`, static, no import);
  3. API-client and external checks;
  4. the application's exports;
  5. `_apply_bff_call_limits`;
  6. `_validate_bff_browser_request`;
  7. `_validate_csrf`;
  8. `_canonical_bff_arguments`, which parses the buffered body;
  9. `_validate_bff_replay_token`;
  10. `@bff_policy`;
  11. the policy hook, which receives `request`.

  Nothing before step 8 uses the body. The replay proof doesn't cover it.
- `pytincture/backend/limit_overrides.py`: `LIMITS`, `BFFCallLimits`, `LimitPolicy`.
- The MCP adapter (`app.py:4854`) builds a request whose body is already in memory
  and runs `_admit_bff_call` itself.
- Live microapps: workers run with `BFF_LIMITS_LOWER_ONLY=true`. A release whose
  declaration is above a lowered host value fails worker startup, and the
  manager only says `Microapp worker exited; inspect <worker.log>`.
- Not touched: authentication request bodies (`_buffer_auth_request_body`), the
  ingress concurrency and queue limits, and `MAX_REQUEST_BODY_BYTES`, all of
  which stay global.

## Decisions
- **D-1: Two new declarable limits: `request_max_bytes` (`BFF_REQUEST_MAX_BYTES`,
  bytes) and `request_ingress_timeout_seconds`
  (`BFF_REQUEST_INGRESS_TIMEOUT_SECONDS`, seconds).** Names follow the settings,
  as in phase 1. (Claude)
- **D-2: Only a method that *raises* either one uses the new order.** Every other
  call, including one that lowers them, keeps today's order exactly: body first,
  then the checks, and the lowered limit is applied when the body is parsed. Existing apps and
  their policy hooks see no change. The cost is two orders to keep correct; both
  get tests. (Claude)
- **D-3: For a raised method, the server finds the operation from the URL first,
  then holds the ingress gates and runs steps 1–7 and 9–11 before reading any
  of the body.** Then it reads the body under the method's limits, takes the
  execution slot, and parses the arguments. Holding the ingress gates bounds how
  many callers can be in the checks at once, the same way uploads are bounded
  today. The checks run under a deadline of `BFF_CALL_TIMEOUT_SECONDS` from when
  they start. The call's own deadline starts at admission, as today. A replay
  proof is spent even if the upload then fails, and the client gets a new one, as after any
  failed call. (user: auth before body; Claude: the details)
- **D-4: A policy hook can't read the body of a raised method.** For those calls
  `request.body()` raises `RuntimeError("The BFF request body is read after
  authorization for methods with a raised upload limit")`, which surfaces as a 500. Hooks
  that need the arguments must not be used with raised uploads; the docs say so.
  (Claude) If this is wrong, a hook that reads the body fails loudly, not silently.
- **D-5: Public (no-auth) methods may raise upload limits.** The developer's
  declaration and the operator's `BFF_LIMIT_CEILINGS` entry are the opt-in. The docs
  say a public method accepts that size from anyone. Whether a method is public
  depends on the application and the deployment (with no login, every method is), so a
  static check would make raised uploads impossible in no-login deployments.
  (user, 2026-12-07, replacing the first D-5, which refused them)
- **D-6: A `request_max_bytes` ceiling above `MAX_REQUEST_BODY_BYTES` is a
  configuration error.** The middleware would refuse those bodies anyway, so say so at
  startup. (Claude)
- **D-7: The manager checks a release's declarations against the host's current
  limits before starting its worker, at install and at start.** It reuses
  `LimitPolicy(lower_only=True).violations` on the release's prebuilt BFF
  manifest. The error is `Microapp <app> release <version> declares limits above
  this host's: <module>:<Class>.<method>: <name>=<value> exceeds <limit> (<SETTING>)`,
  one line per violation. (user: refuse and name them; Claude: wording)
- **D-8: MCP calls keep today's order.** Their body is already in memory, so
  there's nothing to protect. They still get the method's raised byte limit when
  arguments are parsed. (Claude)

## Open questions
None.

## Steps
### [x] S-1: The two limits can be declared, checked and lowered
- Files: `pytincture/backend/limit_overrides.py`, `pytincture/backend/bff.py`
`pytincture/configuration.py` and
  `pytincture/backend/app.py` (D-6), `_canonical_bff_arguments`, which parses with
  `limits.request_max_bytes`, `tests/test_bff_limits.py`.
- Interfaces: `LIMITS["request_max_bytes"]`, `LIMITS["request_ingress_timeout_seconds"]`,
  and the matching `BFFCallLimits` fields.
- Check:
  - a method that lowers `request_max_bytes` to 1 KiB gets 413 naming
    `BFF_REQUEST_MAX_BYTES` with value `1024` for a 2 KiB body;
  - declaring above the global value without a ceiling fails startup;
  - `BFF_LIMIT_CEILINGS={"request_max_bytes": "32MiB"}` with the default 16 MiB
    `MAX_REQUEST_BODY_BYTES` fails configuration;
  - the full suite passes.
- Needs: nothing.
- Done 2026-12-07: `pytest tests/test_bff_limits.py -k upload` → 3 passed; all 3 fail on `main`. Full suite: 1534 passed, 1 skipped. Two phase 1 tests that used `request_max_bytes` as an example of an *unsupported* name now use `request_ingress_max_queue` and `max_concurrency`. Raised values are accepted by validation but don't take effect until S-2.

### [x] S-2: A method with a raised upload limit is authorized before its body is read
- Files: `pytincture/backend/app.py`: the steps of `class_call` before argument parsing move
  into `_authorize_bff_call(request, application, file_path, class_name,
  function_name) -> BFFAuthorization` (user, operation, limits, module path),
  shared by both orders. `_admit_bff_call` looks up the operation from the path
  params and chooses the order. `_buffer_bff_request_body` takes the limits to
  apply. `tests/test_bff_limits.py`.
- Check (a test ASGI `receive` counts body bytes handed to the server), for a method
  declaring `request_max_bytes="12MiB"` with a 12 MiB ceiling:
  - anonymous: 401, 0 body bytes read;
  - signed in, missing CSRF: 403, 0 bytes;
  - signed in, policy hook returns False: 403, 0 bytes;
  - authorized, 10 MiB body: 200, and the method got the body;
  - a public method with the same declaration accepts the 10 MiB body unauthenticated (D-5);
  - authorized, `Content-Length` 13 MiB: 413 naming `BFF_REQUEST_MAX_BYTES` and
    value 12582912, 0 bytes read;
  - `request_ingress_timeout_seconds=30` lets a body trickle for 12 s (the global
    is 10 s), and the global still stops an undeclared method;
  - a policy hook that calls `request.body()` on the raised method gets the D-4
    `RuntimeError`; on an ordinary method it still gets the body;
  - a 9 MiB body to an ordinary method is still 413 at 8 MiB, read before the
    checks, as today;
  - `@bff_stream` methods with a raised limit behave the same;
  - the full suite and the BFF e2e tests pass.
- Needs: S-1.
- Done 2026-12-07: `pytest tests/test_bff_upload_limits.py` → 6 passed in 4 s; 5 fail on the S-1 code. The slow-checks test passes on both, because the old code held no upload slot during the checks; it guards against the new code leaking one. Full suite: 1540 passed, 1 skipped. `npx playwright test --config playwright.e2e.config.mjs --project chromium`: 15 passed.

### [x] S-3: The manager names the limits a release exceeds
- Files: `pytincture/microapps/manager.py`, `tests/test_live_microapps.py` or
  `tests/test_bff_limits.py` (next to `test_microapps_can_only_lower_limits`).
- Check:
  - installing a release that declares `call_timeout_seconds=60` on a host with
    the default 30 fails with the D-7 message, and no worker is started;
  - a host restarted with a lowered limit fails `start()` with the same message
    for the installed release;
  - a release within the limits installs as before.
- Needs: S-1, because the same violation code covers the new limits.
- Done 2026-12-07: `pytest tests/test_bff_limits.py -k "microapps or restarted"` → 3 passed. An install over the limit raises `ValueError` with the D-7 message, and no worker log exists. A restart with a lowered host limit fails `start()` with the same message. The existing install test changed from "worker exited" to that message, and 2 of the 3 tests fail without the change. Full suite: 1541 passed, 1 skipped.

### [x] S-4: Docs
- Files: `docs/configuration.md` (two table rows, the order for raised uploads,
  D-4 to D-6), `docs/contracts/bff-v1.md` ("Per-method limits": request bodies
  are no longer always buffered under the global limit), `docs/bff-guide.md`,
  `docs/live-microapps.md` (D-7), `CHANGELOG.md`.
- Check: docs, configuration and contract tests pass.
- Needs: S-2, S-3.
- Done 2026-12-07: `docs/configuration.md` gets two table rows, a new "Uploads" section (the order, D-4 to D-6, and the replay proof) and the manager error with an example. Also updated: `docs/contracts/bff-v1.md`, `docs/bff-guide.md` and `CHANGELOG.md`. `docs/live-microapps.md` has no limits section; the microapp limits text lives in `configuration.md`, so the D-7 error is documented there. Docs, configuration and contract tests → 346 passed, 1 skipped.

## Likely failures
1. A check that quietly depends on the buffered body (`request._body`, a
   middleware, `_resolve_auth` reading form data) → it hangs or reads the stream itself
   → S-2's "0 body bytes read" assertions catch any read before buffering.
2. Waiting in the checks while holding an ingress slot (a slow policy hook) →
   other uploads queue behind it → it's bounded by the checks' deadline (D-3), and S-2 adds a
   test where a hook sleeps past it: 504, and the ingress slot is released.
3. Two lookups of the same operation (one in admission, one in the handler)
   disagree after a source reload in between → the handler reuses the operation found at
   admission (`request.state.bff_operation`), so there's one lookup per call → S-2.
4. #444 (`isolated_cpu_seconds`) merges first and touches the same `LIMITS`
   table → a trivial merge; rebase this branch when it lands.
5. Generated clients send large bodies with a fixed fetch timeout → covered:
   phase 1 built declared call timeouts into clients. Uploads above the browser's
   own limits are out of scope.

## Not doing
- Streaming request bodies to the BFF (the body is still fully buffered).
- Per-method ingress concurrency or queue limits.
- Changing the order for methods that don't raise an upload limit.
- Per-operation overrides from configuration (phase 3).

## Decided while building
- **D-9: A lowered `request_max_bytes` returns 413, not the parser's 400.** The size check runs before parsing with the method's limit (stage `request parsing`), matching the 413 a global-limit refusal gives. Cost if wrong: none.
- **D-10: Lowered upload limits apply while the body is read, for every call (S-2).** Admission looks the operation up for every call anyway (D-3 needs it), and lowering a limit is safe before authorization. So a lowered timeout or byte limit stops the upload early, not only after the body is buffered. Only *raised* limits wait for authorization. Cost if wrong: none; it's stricter than D-2's wording, and D-2's point (no change for undeclared methods) holds.
- **D-11: The checks stay in `class_call`, in their order; there's no separate `_authorize_bff_call`.** For a raised method the route dependency only looks up the operation and takes the upload slots. The handler skips argument parsing until after the policy hook, then calls `_admit_raised_upload` (read the body under the method's limits, release the upload slots, take the execution slot, restart the call deadline), then parses. That's the same behaviour as S-2's planned split, with far less code moved. `_buffer_bff_request_body` was split into `_check_bff_content_length`, `_acquire_bff_ingress`, `_read_bff_request_body` and `_release_bff_ingress`. Cost if wrong: none; the order and checks are as planned.
- **D-12: GET methods never take the raised path.** A GET BFF has no body. Cost if wrong: none.
- **D-13: The check runs at the start of `_start_worker`, which both `install` and `start` call.** It reads the release's own BFF registry (static, with its prebuilt manifest) against the host's configured values, using `LimitPolicy(lower_only=True)`. The violations are joined one per line after the D-7 header, and the error is a `ValueError`. Cost if wrong: none.
- **D-14: Admission reads only the in-memory registry** (Stephen's review on #445).
  - `BFFRegistry.cached_operation` returns the operation from the current snapshot. It reads no files and takes no lock, and it knows the root only from paths it has already seen, so it never touches the filesystem.
  - `class_call` now always runs the full lookup with source revalidation, inside `_run_bff_thread_stage`, after authentication and while the request holds its slot and deadline. The limits applied there are the ones a raised body is read under. So the method and its limits are confirmed against the source before the larger body is read.
  - Before, admission ran the revalidating lookup in a thread with no slot or timeout, so even a signed-out request waited for slow source reads before its 401.
  - Cost if wrong: if the source changed between admission and the check, a plain call's body was read under the old limits. The call itself still runs under the current ones.
- **D-15: `MAX_REQUEST_BODY_BYTES` is a hard cap in `LimitPolicy`** (`hard_caps`).
  - A `request_max_bytes` declaration above it is a startup violation, whatever the ceilings say. The message names `MAX_REQUEST_BODY_BYTES` as the server's hard cap.
  - Config already refuses an upload ceiling above `max_request_body_bytes`, so on this branch the cap is a second guard. It matters once ceilings are optional (#447).
  - Cost if wrong: none; the middleware refuses those bodies anyway.
