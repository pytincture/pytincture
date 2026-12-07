# Microapps declare their sandbox access, and the sandbox is on by default

Status: approved 2026-12-07

Two decisions from #430 (2026-12-07):
- **Q3:** a microapp declares the access it needs in its own manifest. The
  platform still grants access at install, and a grant the app didn't declare is
  refused.
- **Q7:** live microapps run sandboxed unless the deployment turns it off.

Reviewers then approve a request they can read before installing, and a
deployment that forgets to ask for the sandbox gets it anyway. This builds on
the spike in draft PR #441.

## Today
- **The manager.** `pytincture/microapps/manager.py`:
  - `LiveMicroappManager(..., sandbox=False)` sandboxes only when asked (line 212).
  - `install(..., sandbox_policy=None)` takes the platform's grant, checks its
    shape with `SandboxPolicy.from_value`, and stores it in the release record as
    `release["sandbox_policy"]` (lines 385–427).
  - Nothing compares the grant with anything the app asked for.
  - `sandbox_policy` without `sandbox=True` is refused.
- **`SandboxPolicy`** (`pytincture/backend/sandbox.py:53`) has `read_paths`,
  `write_paths` (absolute, normalised, not `/`), `environment` (variable names),
  `tcp_connect_ports` and `preload` (module names).
- **The manifest.** A backend wheel carries one `pytincture-app.json`
  (`pytincture/packaged_apps.py`). `build_app_manifest` writes it, and
  `python -m pytincture.packaged_apps` is its command-line wrapper.
  `_load_distribution` accepts exactly the keys `schema` (= 1), `application`,
  `requires_pytincture`, `bff_manifest` and `files`. `_stage_release` reads it
  through `_load_distribution`.
- **Landlock.** `landlock_abi()` (`sandbox.py:174`) returns 0 without Landlock.
  With `sandbox=True` on such a kernel, today's error comes only when the worker
  fails.
- **Who constructs a manager:**
  - 26 constructions in the tests (17 in `test_live_microapps.py`), 3 of them
    with `sandbox=True`;
  - `tests/live_microapp_server.py`, with one plain and one sandboxed manager;
  - `scripts/smoke_optional_extra.py microapps`, run in CI on ubuntu-24.04
    (which has Landlock);
  - the Podman demo `demo/microapp-sandbox/host.py`, which passes
    `sandbox=SANDBOX` and grants `SYSTEM_POLICY` to its "system" profile.
- **Not touched:** `EnvironmentMicroappManager` doesn't sandbox.
  `sandbox_grants()` and `platform_permissions()` are what a BFF reads at run
  time, and they don't change.

## Decisions
- **D-1: The declaration is an optional `sandbox` object in `pytincture-app.json`,
  with the same five keys as `SandboxPolicy`, validated by it.** The manifest
  stays `schema: 1`. Without the key, the app declares nothing. Older PyTincture
  versions refuse a manifest with the key, because they accept exact keys only;
  that's the right failure, and `requires_pytincture` can say so up front. Cost if
  wrong: a schema bump later. (Claude)
- **D-2: Declared paths are absolute, as in grants.** Grants are for system
  microapps built for one deployment, so the app knows its paths. A grant may be
  the declared path or a path inside it, which is narrower. A read grant can sit
  inside a declared read *or* write path; a write grant only inside a declared
  write path. Environment names, ports and preloads must each be declared
  exactly. Declaring more than is granted is fine. Cost if wrong: an app shipped
  to two layouts needs two builds, or named mounts later. (Claude)
- **D-3: The check runs where #445's limits check runs, at the start of
  `_start_worker`, so both `install` and `start` refuse.** The error is a
  `ValueError`: "Microapp <id> release <version> is granted access it doesn't
  declare:" with one line per undeclared grant, such as
  `read_paths: /srv/other`. No worker is started. The release stays out of the
  catalog on install, and `start()` fails on restart. (Claude)
- **D-4: `pytincture.microapps.read_sandbox_request(backend: WheelArtifact) -> dict`
  shows reviewers what an app asks for, before install.**
  - It checks the wheel's SHA-256 as install does and reads the one
    `pytincture-app.json` from the archive, refusing more than one, or one larger
    than 4 MiB.
  - It returns `SandboxPolicy(...).to_dict()`, all lists empty when nothing is
    declared. No code is imported or unpacked.
  - Exported from `pytincture.microapps` (`__all__`). It stays out of
    `contracts/public-api-v1.json`, which doesn't list the experimental live
    microapp API.

  (Claude)
- **D-5: `sandbox` defaults to `True`, with an opt-out.**
  - `start()` checks for Landlock first. Without it, it raises `RuntimeError`:
    "Live microapps run sandboxed by default, which needs Linux with Landlock
    (this kernel has none); pass sandbox=False to run them without it".
  - The check is `landlock_abi() >= 1`, which is all the sandbox needs today. A
    minimum version (#430 Q1) would change one constant.
  - `sandbox=False` stays the explicit way to run unconfined, for development
    on macOS, for example.

  (user: Q7; Claude: the error)
- **D-6: Existing tests that aren't about the sandbox pass `sandbox=False`
  explicitly.** So does the plain manager in `live_microapp_server.py`. They keep
  testing what they test now, and still run on a machine without Landlock. The
  default itself is covered by new tests and by the CI smoke script, which keeps
  the default. (Claude)
- **D-7: Releases installed by the spike before this change need no migration.**
  The spike is unreleased. A stored grant with no declaration behind it is simply
  refused at `start()` under D-3. (Claude)

## Open questions
- **Q-1 (Stephen, #430 Q1):** the minimum Landlock version. No step waits for it;
  D-5 uses ABI 1 until it's answered.

## Steps
### [x] S-1: Manifests carry a sandbox declaration
- Files: `pytincture/packaged_apps.py`, `tests/test_packaged_apps.py`.
- Interfaces:
  - `build_app_manifest(..., sandbox=None)`, where `sandbox` is a mapping or a
    `SandboxPolicy`, written only when given;
  - the command line gets `--sandbox FILE` (a JSON file);
  - `PackagedApplication.sandbox: SandboxPolicy | None`;
  - `_load_distribution` accepts the optional key and validates it.
- Check: `pytest tests/test_packaged_apps.py`:
  - a declaration round-trips through build and load;
  - an absent key gives `None`, and old manifests still load;
  - a bad declaration (a relative path, port 0, an unknown key) fails to load
    with `SandboxPolicy`'s message;
  - the command line writes it.
- Needs: nothing.
- Done 2026-12-07: `pytest tests/test_packaged_apps.py` → 17 passed. That covers the round trip (and the path normalised), an absent key giving `None` with existing manifests loading as before, four bad declarations refused at build and at load with `SandboxPolicy`'s message, and the `--sandbox` option. Full suite: 1604 passed, 1 skipped.

### [x] S-2: Install and start refuse undeclared grants
- Files: `pytincture/microapps/manager.py`, `pytincture/microapps/__init__.py`,
  `tests/test_live_microapps.py`.
- Check: `pytest tests/test_live_microapps.py -k "declar or sandbox_request"`
  (these need Landlock; they skip without it, as today's sandbox tests do):
  - a grant equal to, or inside, the declaration installs;
  - an undeclared path, environment name, port or preload, and a write grant on
    a read-only declaration, each fail with the D-3 message naming that line,
    leaving no catalog entry and no worker;
  - a store whose catalog grants more than the manifest declares fails `start()`
    with the same message;
  - `read_sandbox_request` returns the declaration for a declaring wheel and
    empty lists for one that declares nothing, and refuses a SHA-256 mismatch.

  Then the full suite.
- Needs: S-1.
- Done 2026-12-07: `pytest tests/test_live_microapps.py -k "declar or sandbox_request or stored_grant or mid_stream"` → 14 passed. Four grants within the declaration install. Six undeclared grants (another path, a sibling `/srv/reports-old`, a write grant on a read-only path, an environment name, a port, a preload) each fail with the exact D-3 text, leaving no catalog entry or worker log. A catalog edited to grant more fails `start()`. `read_sandbox_request` returns the declaration or empty lists, and refuses a SHA-256 mismatch, two manifests, an oversized manifest and a non-zip. Without the `_start_worker` check, 7 of the 13 new tests fail. Full suite: 1617 passed, 1 skipped.

### [x] S-3: The sandbox is on by default
- Files: `pytincture/microapps/manager.py`, the tests listed under "Today"
  (`sandbox=False` added where D-6 applies), `tests/live_microapp_server.py`,
  `tests/test_live_microapps.py`.
- Check:
  - a manager built without `sandbox` is sandboxed: a BFF can't read
    `/etc/hostname`;
  - with `landlock_abi` faked to 0, `start()` raises the D-5 message, and
    `sandbox=False` starts;
  - the full suite;
  - the CI smoke script `python scripts/smoke_optional_extra.py microapps`;
  - the Chromium e2e for microapps.
- Needs: S-2.
- Done 2026-12-07: `pytest tests/test_live_microapps.py -k "by_default or names_the_opt_out"` → 2 passed. A default manager's BFF gets `PermissionError` reading `/etc/hostname`. With `landlock_abi` faked to 0, `start()` raises the D-5 text and takes no store lock, while `sandbox=False` starts. Both tests fail with the old default. Full suite: 1619 passed, 1 skipped. `scripts/smoke_optional_extra.py microapps` passed (default manager, sandboxed). `npx playwright test --config playwright.microapps.config.mjs --project chromium` → 2 passed, including the declared stream folder (D-9).

### [x] S-4: The demo declares its system access
- Files: `demo/microapp-sandbox/host.py` and its system app source (the
  manifest gets `SYSTEM_POLICY` as its declaration), the demo README.
- Check: rebuild and run the Podman demo, then `CONTAINER_ENGINE=podman` with
  `check.cjs`: 22 of 22 for both profiles as before, plus one new check, that a
  grant beyond the declaration is refused.
- **Changes a running service:** this rebuilds and restarts the local
  `pytincture-sandbox-demo` container. Undo with `podman rm -f
  pytincture-sandbox-demo`. **Ask before running it.**
- Needs: S-3.
- Done 2026-12-07 (run approved by the user): `CONTAINER_ENGINE=podman demo/microapp-sandbox/run.sh on`, then `check.cjs` → exit 0 (Linux 7.3, Landlock ABI 11, rootless Podman). Standard and system each got 22 of 22 as expected; the system app now declares `SYSTEM_POLICY`. The new check passed: `install.py overgrant` was refused with 400, "Microapp overgrant-probe release 0.1.0 is granted access it doesn't declare:" followed by its read path, environment name, port and preload lines. Container removed afterwards with `podman rm -f pytincture-sandbox-demo`.

### [x] S-5: Docs
- Files:
  - `docs/live-microapps.md` (the default, the opt-out, declarations, reviewing
    with `read_sandbox_request`);
  - `docs/packaged-microapps.md` (the manifest key and `--sandbox`);
  - `docs/public-api.md`;
  - `CHANGELOG.md`.
- Check: docs, configuration and contract tests pass.
- Needs: S-4.
- Done 2026-12-07: `docs/live-microapps.md` gets a new "Sandboxing and declared access" section (the default, the opt-out, `read_sandbox_request`, the grant rules, the error, and the same-user caveat from #430 Q6), and two `sandbox=True` mentions now describe the default. Also updated: `docs/packaged-microapps.md` (`--sandbox` and the `sandbox` key), `docs/public-api.md` and `CHANGELOG.md`. The demo README was updated in S-4. Docs, configuration and contract tests → 346 passed, 1 skipped.

## Likely failures
1. Flipping the default makes existing tests run sandboxed, where some rely on
   unconfined behaviour (reading their tmp folders, importing from `sys.path`) →
   D-6 adds `sandbox=False` to them → S-3's full-suite run. Any test that still
   fails is a real difference, and gets recorded.
2. A deployment upgrading from 1.0.x starts a store of unsandboxed releases on a
   kernel without Landlock → `start()` fails with the D-5 message before any
   worker starts, not halfway → S-3 checks it with `landlock_abi` faked.
3. A wheel with two `pytincture-app.json` files, or a huge one, given to
   `read_sandbox_request` → refused without unpacking anything → S-2.
4. A grant path that looks inside a declared one through `..` or a symlink →
   `SandboxPolicy` already refuses `..`, and the comparison works on the
   normalised strings, never touching the file system. Symlinks are Landlock's
   business at run time, where it follows the real path → S-2 tests `..`.
5. The streaming and limits work in other PRs (#445 edits `_start_worker` too) →
   a merge conflict in `_start_worker`, resolved when either merges → noted in
   the PR.

## Not doing
- Named mounts or host-relative paths in declarations (D-2).
- Reasons or descriptions per declared item.
- Sandboxing `EnvironmentMicroappManager`.
- A minimum Landlock version (Q-1), per-app users or containers (#430 Q6), and
  host-based network grants (#430 Q5: an egress proxy, separate work).

## Decided while building
- **D-8: `read_sandbox_request` copies the wheel to a private temporary folder, checks the hash there and reads that copy,** as install does. So the file read is the one hashed. Cost if wrong: none.
- **D-9: The two existing callers that grant a folder now declare it.** These are the mid-stream test and the browser e2e fixture's stream app (`stream_artifacts(..., sandbox=...)`). Under D-3 their grants would otherwise be refused. Cost if wrong: none.
- **D-10: Likely failure 1 didn't happen.** With only the default flipped, all 161 tests in the microapp test files passed sandboxed. The 23 explicit `sandbox=False` constructions (D-6) are there so the tests also run without Landlock, not because any test needed to run unconfined. Cost if wrong: none.
- **D-11: The demo's refusal check uses a third profile, `overgrant`.** It is the standard app under its own id, offered `SYSTEM_POLICY`. The host turns the manager's `ValueError` into a 400 carrying the message, and `install.py` prints it and exits 1. The checker runs it only when the demo's mode is `on`. Cost if wrong: none.
