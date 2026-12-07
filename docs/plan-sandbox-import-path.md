# Keep release code out of unconfined processes

Status: approved 2026-12-07

A live microapp worker in sandboxed mode should never run release code; only the
confined children should. Today it can: the release's package folder is put first on the
import path of both the worker and the fork server, before either is confined. A release
that ships a package called `uvicorn`, `json` or `logging` runs that code in the
worker, which holds the platform's whole configuration, session secret included. Or it runs it
in the fork server before Landlock, where it can read the store and the other
releases. This plan stops that, so the sandbox boundary holds against a hostile release.

## Today
- `pytincture/microapps/manager.py` `_start_worker` launches the worker with
  the host's import path. `pytincture/microapps/worker.py:10` then does
  `sys.path.insert(0, payload["site"])`, the release's unpacked wheels. Only
  after that does it import `PytinctureConfig`, `create_packaged_app` and `uvicorn`, which
  pull in `uvicorn`, `click`, `watchfiles`, `logging`, `pickle`, `queue`,
  `multiprocessing` and more. Reproduced 2026-12-07: a fake release folder with
  `uvicorn/__init__.py` ran during those imports.
- `create_packaged_app` → `load_packaged_app` finds the release with
  `metadata.distribution(name)`, which searches `sys.path`. This is the only reason
  the worker needs the release folder on its path in sandboxed mode.
- `pytincture/backend/sandbox.py` `SandboxForkServer._ensure` starts the fork server
  with `sys.path[:0] = <the worker's sys.path>`, release folder included. `serve` then
  imports `pytincture.backend.execution`, `asyncio`, `tempfile` and others, and
  only then calls `apply_landlock`. `_code_paths()` turns the same `sys.path` into the
  Landlock read rules.
- `_verify_dependencies` (`manager.py:107`) refuses only a distribution named
  `pytincture`. Top-level names inside a wheel aren't checked.
- Not touched: `trusted-thread` and `isolated-process` live workers. They run release code in
  the worker or in unconfined children by design, so the release folder stays first
  on their path.

## Decisions
- **D-1: In sandboxed mode the worker never has the release folder on its import path.**
  It locates the distribution with `metadata.distributions(path=[site])` instead. The
  release folder reaches the fork server only as an explicit setting. (Claude) If this is
  wrong, some worker-side code that does need release modules fails at startup, loudly.
- **D-2: The fork server starts with the host's import path only, and adds the
  release folder after it confines itself.** The release folder goes first on the path
  after Landlock and seccomp, so children see release dependencies before host
  copies, as today. Shadowing then happens only inside confined processes, where it can't reach
  anything new. Landlock read rules still include the release folder. (Claude)
- **D-3: Install refuses top-level names that are standard-library modules or
  `pytincture`.** Checked against `sys.stdlib_module_names`, over the top-level
  packages, modules and namespace folders in the unpacked site (not `*.dist-info`).
  No real wheel ships these, and the check also covers `isolated-process` workers.
  Wheels that bundle their own copy of a host package (e.g. `requests`) stay allowed,
  because existing releases do that and D-1/D-2 make it harmless in sandboxed mode.
  (Claude) If this is wrong, a release with an odd top-level name such as `test` stops installing,
  with an error that names it.
- **D-4: The worker gets the release folder as a new setting,
  `bff_sandbox_import_paths` / `BFF_SANDBOX_IMPORT_PATHS`** (JSON list of absolute
  paths, default empty), set by the manager only in sandboxed mode. `SandboxedBFFExecutor`
  passes it to `SandboxForkServer(import_paths=...)`. A setting rather than reading
  `sys.path` makes the dependency explicit. (Claude)

## Open questions
None.

## Steps
### [x] S-1: The fork server confines itself before release code is importable
- Files: `pytincture/backend/sandbox.py`, `pytincture/backend/execution.py`,
  `pytincture/backend/app.py`, `pytincture/configuration.py`, `docs/configuration.md`,
  `tests/test_sandbox.py`.
- Interfaces: `SandboxForkServer(..., import_paths=())`;
  `SandboxedBFFExecutor(..., import_paths=None)`; setting `bff_sandbox_import_paths`
  (D-4). The fork server's config message gains `import_paths`. `serve` prepends them to
  `sys.path` after `apply_landlock`/seccomp and before `preload`. The bootstrap
  `sys.path` excludes them, and so do `read_paths` derived from `sys.path`, which
  add them back explicitly as read-only.
- Check: `pytest tests/test_sandbox.py`. A new test builds an import path folder with
  `json.py` and `asyncio/__init__.py` that write a marker file to `tmp_path` (outside
  every grant). It passes that folder as `import_paths` and runs a call whose BFF module
  imports a helper from the same folder. Expect: the call succeeds, the helper import works,
  and the marker doesn't exist. It must fail before the change (marker written by the fork
  server). Full suite and microapp e2e still pass.
- Needs: nothing.
- Done 2026-12-07: `pytest tests/test_sandbox.py -k "release_code or import_paths"` → 5 passed. The same release folder put on the worker's path as today (no `import_paths`): its `asyncio` and `tempfile` ran in the fork server before Landlock (marker written twice, once per retry), and the call failed. Full suite: 1592 passed, 1 skipped. Microapp e2e: 2 passed.

### [x] S-2: The sandboxed worker never puts the release on its import path
- Files: `pytincture/microapps/worker.py`, `pytincture/microapps/manager.py`,
  `pytincture/packaged_apps.py`, `tests/test_live_microapps.py`.
- Interfaces: `load_packaged_app(distribution, *, expected_version=None, path=None)` and
  `create_packaged_app(..., path=None)`. With `path`, it uses
  `metadata.distributions(path=path)` and requires exactly one match by name. The worker
  payload gains `"sandboxed": bool`. When true, `worker.run` doesn't touch
  `sys.path` and passes `path=[site]`. The manager sets
  `BFF_SANDBOX_IMPORT_PATHS=[site]`.
- Check: a new live-manager test installs a sandboxed release whose wheel also contains
  `uvicorn/__init__.py`, which writes a marker outside the store. (`uvicorn` isn't a
  standard-library name, so S-3 doesn't refuse it; standard-library names are S-3's job.)
  The worker starts, the page loads, a BFF call returns, and the marker doesn't exist. It
  fails before the change. Non-sandboxed managers still import release modules as before
  (existing tests).
- Needs: S-1.
- Done 2026-12-07: `pytest tests/test_live_microapps.py -k never_imports` → 1 passed. The BFF imports a top-level package of the release, so the release still reaches the children. With the worker change stashed, the worker ran the release's `uvicorn` and exited at startup. Full suite: 1593 passed, 1 skipped. Microapp e2e: 2 passed; its sandboxed test loads the page in real Pyodide, which covers likely failure 1.

### [x] S-3: Install refuses standard-library and `pytincture` top-level names
- Files: `pytincture/microapps/manager.py` (`_verify_dependencies` or a new
  `_verify_top_level(site)` called from `_stage_release`), `tests/test_live_microapps.py`.
- Values: error text `Microapp wheels cannot provide top-level module <name>`. Names
  come from site entries: `<name>/` directories other than `*.dist-info`, and `<name>.py`
  files. Refused if `name in sys.stdlib_module_names or name == "pytincture"`.
- Check: install of a wheel shipping `json.py`, `logging/` or `pytincture/` fails with
  that message and leaves no staged release. A wheel shipping its own `requests/` still installs.
- Needs: nothing.
- Done 2026-12-07: `pytest tests/test_live_microapps.py -k "top_level or bundled"` → 5 passed: `json.py`, `logging/`, `pytincture/` and `asyncio.pyc` are refused with no catalog change and no `site` folder left; a bundled `requests/` installs and its BFF answers; a `.pth` file's code never runs (likely failure 3). With the check turned off, the 4 refusal tests fail. Full suite: 1598 passed, 1 skipped.

### [x] S-4: Docs and the draft PR
- Files: `demo/microapp-sandbox/README.md` (add to the list of what's confined: release
  code never runs in the worker or the unconfined fork server), `docs/live-microapps.md`,
  `CHANGELOG.md`, PR #441's description.
- Check: docs and contract tests pass. The Podman demo is optional here. If run, ask first;
  expect 22 of 22 for both apps.
- Needs: S-1, S-2, S-3.
- Done 2026-12-07: docs, configuration and contract tests → 346 passed, 1 skipped. The demo README, `live-microapps.md`, `CHANGELOG.md` and PR #441's description describe the change. The Podman demo wasn't rerun.

## Likely failures
1. Worker-side code in sandboxed mode that does import release modules (a widgetset,
   the frontend entrypoint, a policy hook resolved against the release) → it fails at
   worker start with `ModuleNotFoundError` → S-2's check runs a full install, page
   load and BFF call, not just a BFF call.
2. Preloaded libraries from release dependency wheels → they must still import, because preload
   runs after the release folder is added → S-1 adds a preload of a module that lives only in
   `import_paths`.
3. `.pth` files in a release wheel → ignored today, because nothing calls `site.addsitedir`,
   and still ignored. S-3's test asserts a `.pth` file is inert.
4. A release whose own module shares a name with a lazily imported host module (e.g.
   `uvloop`, which uvicorn tries) → harmless after S-2, since the worker can't see it. S-2's
   fake `uvicorn` covers the same path.

## Not doing
- Removing the platform session secret from the worker. That needs the host to assert the
  user, which changes how live microapps authenticate on `main`. It's #443.
- Changing `trusted-thread` or `isolated-process` workers' import paths.
- Refusing wheels that bundle copies of host packages.

## Decided while building
- **D-5: Import paths are checked when the executor is created, and resolved with `realpath`.** A bad value fails at startup, like the scratch limits (limits plan D-12). Any `sys.path` entry that resolves to an import path is left out of the fork server's starting path, so a worker that still has the release on its path (S-2 not done, or a non-live deployment) doesn't undo S-1. Cost if wrong: none expected.
- **D-6: Top-level `.pyc` files count as modules too.** Python imports a sourceless `json.pyc` from a path entry, so `.py` and `.pyc` stems are both checked; `__pycache__` is skipped. Cost if wrong: none.
