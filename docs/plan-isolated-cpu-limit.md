# Per-method CPU limit for isolated BFF calls (#436)

Status: approved 2026-12-07

In `isolated-process` mode every call's child gets the same CPU-time limit,
`BFF_ISOLATED_CPU_SECONDS` (30 s by default), whatever its `@bff_limits`
declaration says. So a CPU-bound method declared with `call_timeout_seconds=120`
is killed after about 30 CPU-seconds and its timeout never matters. #436 chose
option 1: `@bff_limits` can declare the CPU limit too, within an operator ceiling,
like every other limit. When a call does run out of CPU, the response will say so
and name the setting, instead of a generic 500.

## Today
- `pytincture/backend/limit_overrides.py`: `LIMITS` maps each declarable name to
  its global setting and kind. `BFFCallLimits` holds the resolved values for one
  call. `LimitPolicy.resolve` applies declarations under ceilings, and
  `lower_only` (live microapps) makes the ceiling the global value.
- `pytincture/backend/execution.py`: `IsolatedBFFInvocation` carries
  `result_max_*` overrides (`None` means the executor's value). But
  `ProcessIsolatedBFFExecutor.execute` passes `self.cpu_seconds` to every child,
  and `_apply_process_limits` sets it as the `RLIMIT_CPU` soft limit (rounded up,
  and capped by any hard limit).
- `pytincture/backend/app.py:4575` builds the invocation from `limits`, but only
  for the result limits. `BFF_ISOLATED_CPU_SECONDS` is a module global (`app.py:5390`), so
  `LimitPolicy`'s `globals()[setting]` lookup already finds it.
- A child killed by `SIGXCPU` exits without a reply, so `execute` raises
  `IsolatedExecutionFailed("isolated BFF process exited")`, which becomes a 500
  (`app.py:4607`).
- Docs: `docs/configuration.md` "Per-method BFF limits" table and the "Ceilings
  apply to each call" paragraph; `docs/bff-guide.md`. PR #442 (open) adds "raise
  `BFF_ISOLATED_CPU_SECONDS` with a timeout" notes to both, which this plan
  replaces.
- Not touched: `trusted-thread` mode, which has no CPU limit; memory limits;
  the sandbox spike (#441), which gets the same change when it merges `main`.

## Decisions
- **D-1: The declared name is `isolated_cpu_seconds`, a "seconds" limit for
  `BFF_ISOLATED_CPU_SECONDS`.** It's named after its setting, like the others,
  and the `isolated_` prefix says it only applies in isolated modes. Fractions are
  allowed and rounded up, as the global value already is. (Claude)
- **D-2: No coupling to `call_timeout_seconds`.** Raising a timeout doesn't raise
  the CPU limit; a method that needs both declares both. That's #436 option 1, as
  decided on 2026-12-07. (user)
- **D-3: In `trusted-thread` mode a declared CPU limit is accepted and ignored**,
  like the global setting. Ceilings are still checked at startup, so a
  declaration that's invalid in one mode is invalid in all. (Claude)
- **D-4: Running out of CPU returns 504 with limit metadata naming
  `BFF_ISOLATED_CPU_SECONDS` and the value that applied (stage `execution`).**
  It's the same status as the call timeout, because to the caller both mean the
  call ran out of its time budget, and generated clients already treat 504 as a
  timeout. The `X-Pytincture-Limit` header tells the two apart. Only an exit by
  `SIGXCPU` counts. A `SIGKILL`, which a finite hard limit or the OOM killer can
  cause, stays a generic failure, because the two can't be told apart. If this is
  wrong, the status is the only thing to change, and clients read the setting
  name anyway. (Claude)

## Open questions
None.

## Steps
### [x] S-1: `@bff_limits(isolated_cpu_seconds=...)` sets the child's CPU limit
- Files: `pytincture/backend/limit_overrides.py`, `pytincture/backend/execution.py`,
  `pytincture/backend/app.py`, `tests/test_bff_limits.py`.
- Interfaces:
  - `LIMITS["isolated_cpu_seconds"] = _Limit("BFF_ISOLATED_CPU_SECONDS", "seconds")`.
  - `BFFCallLimits.isolated_cpu_seconds: float`.
  - `IsolatedBFFInvocation.cpu_seconds: float | None = None`. `execute` uses it
    when set, otherwise `self.cpu_seconds`.
  - `app.py` passes `cpu_seconds=limits.isolated_cpu_seconds`.
  - `BFF_LIMIT_CEILINGS` accepts `"isolated_cpu_seconds"` with no other change.
- Check: `pytest tests/test_bff_limits.py`, with the global limit at 1 s and a
  method that burns about 2 s of CPU (a loop on `time.process_time()`):
  - with no declaration it fails;
  - with `isolated_cpu_seconds=4` and a ceiling of 4 it returns;
  - with `isolated_cpu_seconds=4` and no ceiling, startup fails with
    `isolated_cpu_seconds=4.0 exceeds 1.0 (BFF_ISOLATED_CPU_SECONDS)`;
  - with the global limit at 4, declaring `isolated_cpu_seconds=1` makes it fail
    (lowering works);
  - under `BFF_LIMITS_LOWER_ONLY=true`, a ceiling of 4 is ignored.

  The full suite passes.
- Needs: nothing.
- Done 2026-12-07: `pytest tests/test_bff_limits.py -k cpu` → 3 passed in 7 s; all 3 fail on the old code (the name and ceiling are unknown). Full suite: 1534 passed, 1 skipped. Until S-2, running out of CPU is still the generic failure.

### [x] S-2: Running out of CPU is reported as a limit
- Files: `pytincture/backend/execution.py` (new `IsolatedCPULimitExceeded(IsolatedExecutionFailed)`,
  raised when the child's `exitcode == -signal.SIGXCPU`, carrying the applied
  seconds), `pytincture/backend/app.py` (maps it to 504 with
  `limit_detail("BFF_ISOLATED_CPU_SECONDS", seconds, None, "execution")`),
  `tests/test_bff_limits.py`.
- Values: status 504. The headers are `X-Pytincture-Limit: BFF_ISOLATED_CPU_SECONDS` and
  `X-Pytincture-Limit-Value` set to the applied value. The value is the resolved limit rounded up to whole
  seconds, as set on the child, not the declared fraction.
- Check: S-1's failing cases return 504 with those headers, not 500. A child that
  exits by `os._exit(3)` still gives the generic failure. Because it subclasses
  `IsolatedExecutionFailed`, any code that catches the generic error still catches it.
- Needs: S-1.
- Done 2026-12-07: `pytest tests/test_bff_limits.py tests/test_limit_diagnostics.py` → 103 passed. Running out of CPU gives 504 with `X-Pytincture-Limit: BFF_ISOLATED_CPU_SECONDS` and value `1`. A child that calls `os._exit(3)` is still the generic failure. In the test the kill arrived mid-reply (`EOFError`), so likely failure 4 is exercised. On the S-1 code the 504 test fails. Full suite: 1535 passed, 1 skipped.

### [x] S-3: Docs
- Files: `docs/configuration.md` (a table row for `isolated_cpu_seconds`, and the
  "Ceilings apply to each call" paragraph says to declare it instead of raising the
  global value), `docs/bff-guide.md`, `docs/public-api.md` if it lists names,
  `CHANGELOG.md` (closes #436).
- Check: docs, configuration and contract tests pass.
- Needs: S-2. If #442 has merged by then, replace its notes; if not, update #442
  to match, so the two don't contradict each other.
- Done 2026-12-07: `docs/configuration.md` (a table row, and the ceilings paragraph says to declare `isolated_cpu_seconds`, that a container's hard limit wins, and what the 504 looks like), `docs/bff-guide.md` and `CHANGELOG.md`. `docs/public-api.md` lists no names, so it's unchanged. Docs, configuration and contract tests → 346 passed, 1 skipped. #442 was open, so its "raise `BFF_ISOLATED_CPU_SECONDS`" notes were taken out (`44007fd`, `bb1ea9b`), and its #437 rebuild note moved next to the proxy description so the two PRs don't edit the same lines.

## Likely failures
1. CPU-burning tests are slow or flaky on shared CI runners → the burn loop
   measures `time.process_time()`, not wall time, and the limits are whole seconds
   (1 s vs about 2 s of work), so a busy runner only makes the test slower → S-1.
2. A finite hard `RLIMIT_CPU` in the container (`_apply_process_limits` caps the
   soft limit at it) → a declaration above it gets the hard limit, and the child may get
   `SIGKILL` rather than `SIGXCPU` → S-2 reports the resolved value, and only for
   `SIGXCPU`. S-3's docs say a container's hard CPU limit always wins.
3. Prebuilt manifests from older builds don't have the new name → nothing changes for
   them; they resolve to the global value → covered by the existing prebuilt
   manifest tests in the full suite.
4. A spawned child that dies of `SIGXCPU` while sending its reply → the
   reply is incomplete, and today that's "invalid isolated BFF response" → S-2 checks
   the exit code before decoding a partial message.

## Not doing
- Coupling the CPU limit to the call timeout (D-2).
- Per-method memory limits.
- The sandbox spike's executor and stream path (#441). They pick this up when the
  spike merges `main`.

## Decided while building
- **D-5: `BFF_ISOLATED_CPU_SECONDS` joins the settings that limit diagnostics accept** (`limit_diagnostics._LIMITS`, labelled "Isolated BFF call exceeded its CPU-time limit", unit "CPU seconds"). Without it `limit_detail` rejects the setting. Browser and generated clients read the setting name from the headers, so they need no change. Cost if wrong: none.
