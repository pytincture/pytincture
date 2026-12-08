# Sandbox process and scratch limits

Status: approved 2026-12-07

Closes two gaps listed in `demo/microapp-sandbox/README.md` ("Limits and open questions"):

- A sandboxed BFF call can fork without limit (a fork bomb). Forked processes also outlive the call.
- All calls of a release share one scratch folder with no size limit. So one call can fill the disk, and users' calls can read each other's files.

After this, sandboxed children can start threads but not processes. Each call gets its own scratch folder, which is capped in size and file count and deleted when the call ends. This is for the microapp sandbox spike (#430, draft PR #441).

## Today

- `pytincture/backend/sandbox.py`:
  - **seccomp** (`apply_seccomp`, about line 301) is applied in each child only. It denies `DENIED_SYSCALLS` (line 248), makes `clone3` fail with ENOSYS so glibc falls back to `clone`, and denies `clone` only with namespace flags (`_CLONE_NAMESPACES`, line 268). Plain `fork()` works.
  - **Dying with the fork server:** `_child` (line 387) sets `PR_SET_PDEATHSIG` for the direct child only. A grandchild doesn't inherit it, so it keeps running after its call is killed. It stays confined, but nothing ever stops it.
  - **Scratch:** a single folder, `config["scratch"]`. The fork server (`serve`, line 422) and each child both get `WRITE` on all of it through `_rules` (line 375). The child `chdir`s into it, and `HOME` is set to it with `TMPDIR=<scratch>/tmp`. Nothing deletes anything in it, and there's no size limit.
  - **Fork server loop:** it keeps `children` as pidfd → kill deadline, and removes an entry when its pidfd becomes readable (the child exited).
- `pytincture/backend/execution.py`: `SandboxedBFFExecutor` (line 747) keeps one `SandboxForkServer` per code folder, all sharing the same `scratch_path`. Several uvicorn workers may also share `BFF_SANDBOX_SCRATCH_PATH`.
- `pytincture/microapps/manager.py:316`: each release's scratch is `<store>/<app>/<release>/scratch`.
- **Settings:** `pytincture/configuration.py` (`bff_sandbox_scratch_path`, line 713) and `pytincture/backend/app.py:5619`. `BFF_ISOLATED_MEMORY_BYTES` defaults to 1 GiB, which also caps how many threads a child can start.
- **Tests that rely on the shared scratch folder:**
  - `tests/test_app.py` (`_writable`, sandboxed mode)
  - `tests/test_live_microapps.py` (`test_a_browser_leaving_mid_stream_stops_the_sandboxed_child`)
  - the e2e gate files in `tests/live_microapp_server.py` and `STREAM_BFF`
  - the demo probe `_scratch_round_trip`, which only writes in its working folder and keeps working
- **No sandbox unit tests:** `tests/` has none; only the Podman demo (`demo/microapp-sandbox`, 17 checks) exercises it.

Must not change: trusted and `isolated-process` modes, the system-app grants (`write_paths` and the rest of `SandboxPolicy`), and the streaming behaviour just built.

## Decisions

- **D-1: Allow threads, refuse processes.** In seccomp:
  - `clone` without `CLONE_THREAD` (0x00010000) fails with EPERM, so `fork`, `vfork` and `posix_spawn` all fail.
  - The `fork` and `vfork` syscalls fail with EPERM where the architecture has them.
  - `clone3` keeps returning ENOSYS, so glibc retries with `clone`.

  EPERM, not EAGAIN, so code doesn't retry. Programs can't run anyway (exec is denied), so very little legitimate code is lost. What goes: `multiprocessing` and `os.fork` inside a BFF.

  Cost if wrong: a library that forks without exec stops working in sandboxed mode and must run elsewhere. (Claude)
- **D-2: No process-count rlimit.** `RLIMIT_NPROC` counts every process of the user, and children run as the same user as the service, so it would limit the service itself. The number of threads is bounded instead by `BFF_ISOLATED_MEMORY_BYTES` (about 8 MiB of address space per thread stack, so about 120 threads at 1 GiB) and by the CPU limit. (Claude)
- **D-3: Every call gets its own scratch folder, deleted when the call ends.** Nothing persists between calls:
  - The child's working folder, `HOME` and `TMPDIR` (`<call>/tmp`) are inside it.
  - The child's own Landlock layer grants `WRITE` only to that folder, not to the scratch root or other calls.
  - A system app that needs files to persist gets a `write_paths` grant from the platform, as today.

  This closes the cross-user leak as well as the quota. Cost if wrong: an app that cached files in `HOME` does that work again on every call. That's slower but not broken. (Claude)
- **D-4: Folder layout and cleanup.**
  - Call folders live in `<scratch>/calls/<server>/<call>/`:
    - `<server>` is `<pid>-<8 random hex>` per fork server
    - `<call>` is the child's pid plus a counter
  - Each fork server holds an exclusive `flock` on `<scratch>/calls/<server>/.lock` for its whole life.
  - The fork server creates the call folder before forking. It deletes the folder when the child's pidfd shows the child exited, including after a kill.
  - On start, a fork server deletes every other `<server>` folder whose lock it can take. Those belong to dead servers.
  - On a normal exit (idle, or the worker closing the control socket), it deletes its own folder.
  - Deleting uses `shutil.rmtree` with an error handler that makes the entry writable and tries again. It never follows symlinks.

  Locks rather than pids, because several fork servers, and several uvicorn workers, share one scratch root, and pids get reused. (Claude)
- **D-5: Limits per call.** Two new settings:
  - `BFF_SANDBOX_SCRATCH_MAX_BYTES` (default 134217728, 128 MiB)
  - `BFF_SANDBOX_SCRATCH_MAX_FILES` (default 10000), counting files, folders and links

  Both must be positive integers; startup fails otherwise. They apply to system apps too. Granted `write_paths` are not counted (D-8). (Claude)
- **D-6: How the limits are enforced.**
  - **One file:** the child sets `RLIMIT_FSIZE` to `MAX_BYTES`. CPython ignores SIGXFSZ, so an oversized write raises `OSError` (EFBIG), which BFF code can catch.
  - **The whole folder:** every 0.2 s while it has children, the fork server walks each call folder with `os.scandir`, without following symlinks. It adds up `st_blocks * 512` (disk actually used) and counts entries, and stops early once either is over.
  - **Over a limit:** the fork server kills the child (SIGKILL) and writes one JSON line to its stderr (the worker log): `{"event": "sandbox.scratch.limit_exceeded", "setting": ..., "limit": ..., "observed": ..., "pid": ...}`. The call fails like any child crash: an ordinary call gets the existing isolated-failure error, and a stream is cut off with `reason=failed`.
  - **Overshoot:** a fast writer can go over by what it writes in 0.2 s, and concurrent calls each have their own allowance. Real disk quotas need root (see "Not doing").

  Cost if wrong: the polling might be too slow or too costly. S-3 measures both. (Claude)
- **D-7: Tests run on the real kernel.** A new `tests/test_sandbox.py` drives `SandboxedBFFExecutor` with real BFF modules. It skips, with the reason, when `landlock_abi() == 0` or libseccomp is missing; CI has both, as PR #441 showed. Tests that used to write into the shared scratch folder get a `write_paths` grant instead, and the e2e BFF finds that folder through `sandbox_grants()`. (Claude)
- **D-8: Granted `write_paths` stay unlimited.** The platform chose those folders and owns their size. (Claude)

## Open questions

None block building.

## Steps

### [x] S-1: Sandboxed children can start threads but not processes
- Files:
  - `pytincture/backend/sandbox.py`: the `clone`, `fork` and `vfork` rules in `apply_seccomp`, with a comment on why.
  - `tests/test_sandbox.py` (new).
  - `demo/microapp-sandbox/app/probe.py`: two new checks, "Start another process (fork)" (blocked) and "Start a thread" (allowed).
- Values: `CLONE_THREAD = 0x00010000`. The rule is `clone` with `(arg0 & CLONE_THREAD) == 0` → EPERM.
- Check: `uv run python -m pytest tests/test_sandbox.py -q`. In BFFs run by a `SandboxedBFFExecutor`:
  - **Fork refused:** `os.fork()` raises `PermissionError`, and the BFF returns that it did.
  - **Threads still work:** `threading.Thread`, `ThreadPoolExecutor` and `asyncio.to_thread` all return results.
  - **No lingering processes:** a BFF that tries to fork a sleeper (written before the fix, and failing then) leaves no process from that call running 1 s after the call returns. The BFF writes its pids to a granted folder for the test to check.
  - **Libraries that try to fork fail politely:** `ctypes.util.find_library("c")` returns without raising. `multiprocessing.Process(...).start()` raises `PermissionError`.

  Then `tests/test_isolated_streaming.py` and the stream tests in `tests/test_app.py` still pass, and the full suite passes.
- Needs: nothing
- Done 2026-12-07: `pytest tests/test_sandbox.py` failed 3 of 4 before the rule; the forked sleeper (pid 166177) was still running 1 s after its call returned. After the rule: 4 passed, twice. Full suite: 1577 passed, 1 skipped. Microapp e2e: 2 passed. The demo probe gained the two checks; the demo itself runs in S-4.

### [x] S-2: Each call has its own scratch folder, deleted afterwards
- Files:
  - `pytincture/backend/sandbox.py`: `serve`, `_child` and `_rules`, which gains the writable folder as an argument.
  - `tests/test_sandbox.py`.
  - The tests moved to a `write_paths` grant: `tests/test_app.py` (`_writable`), `tests/test_live_microapps.py`, `tests/live_microapp_server.py` and `STREAM_BFF`.
- Interfaces: the layout and lock in D-4. A child's `os.getcwd()`, `HOME` and `TMPDIR` point into its call folder. `sandbox_grants()` is unchanged.
- Check: `pytest tests/test_sandbox.py`:
  - **Kept for the call:** a file written by one call exists while that call runs, and the folder is gone within 1 s after it returns. A stream keeps its folder until the stream ends.
  - **Calls can't see each other:** a second call can't see the first call's files, even while the first is still streaming. Writing into the first call's folder or the scratch root raises `PermissionError`.
  - **Messy folders still go:** a folder the child made unwritable (`chmod 0`) is still deleted.
  - **Dead servers' folders are cleaned up:** a leftover `calls/<server>` folder with no lock holder is removed when the next fork server starts. One whose lock is held by a live fork server (a second executor on the same scratch root) is left alone.

  Then the full suite, `npm test`, and `npx playwright test --config playwright.microapps.config.mjs` pass.
- Needs: S-1
- Done 2026-12-07: `pytest tests/test_sandbox.py` → 8 passed. Covered: separate folders with the right `cwd`, `HOME` and `TMPDIR`, each gone within 1 s; a streaming call's folder kept while it streams, and unreadable and unwritable to another call, as is the scratch root; a `chmod 0` folder deleted; a dead server's folder removed while a live one's stays. Full suite: 1581 passed, 1 skipped. Microapp e2e: 2 passed, twice (gate files now in a granted folder, found through `sandbox_grants()`). `npm test`: 83 passed.

### [x] S-3: Scratch use is capped per call
- Files:
  - `pytincture/configuration.py`: `bff_sandbox_scratch_max_bytes` and `bff_sandbox_scratch_max_files`, with validation.
  - `pytincture/backend/app.py`: read them and pass them to `SandboxedBFFExecutor`.
  - `pytincture/backend/execution.py`: `SandboxedBFFExecutor` → `SandboxForkServer`.
  - `pytincture/backend/sandbox.py`: the config JSON, `RLIMIT_FSIZE` in `_child`, and the walk and kill in `serve`.
  - `docs/configuration.md` (two rows), `tests/test_sandbox.py`.
- Values: the defaults and log line in D-5 and D-6. The walk runs every 0.2 s.
- Check: `pytest tests/test_sandbox.py`, with 1 MiB and 50 files as the limits:
  - **One big file:** a single 2 MiB write raises `OSError` with EFBIG inside the BFF, which catches it and returns normally.
  - **Many small files:** 4 files of 512 KiB each: the child is killed within 1 s, the call fails, the log line appears with `BFF_SANDBOX_SCRATCH_MAX_BYTES`, the folder is deleted, and the next call succeeds.
  - **Too many files:** 60 empty files: killed, with `BFF_SANDBOX_SCRATCH_MAX_FILES`.
  - **Under the limits:** nothing happens.
  - **Streams:** a stream that writes 256 KiB per item is cut off with `reason=failed`.
  - **Bad settings:** a non-positive or non-integer value fails at startup with a message that names the setting.
  - **Walk cost:** walking 10,000 files takes under 50 ms on this machine (logged, not asserted, because CI machines vary).

  Then the full suite passes.
- Needs: S-2
- Done 2026-12-07: `pytest tests/test_sandbox.py` → 14 passed, 3 runs in a row. Covered: a 2 MiB write gets EFBIG while 100 KiB is fine; 4 × 512 KiB and 60 empty files each stopped in under 2.5 s (the BFF would have lingered 3 s), with one log line naming the right setting, the folder deleted and the next call fine; a stream cut off after 3 to 19 items with `failed` set; bad limit values refused. Walking 10,000 files took 22.8 ms. Full suite: 1587 passed, 1 skipped (`docs/configuration.md` rows match the settings). Microapp e2e: 2 passed.

### [x] S-4: Docs, demo and the draft PR
- Files:
  - `demo/microapp-sandbox/README.md`: "Limits and open questions" drops "Process count" and "Shared scratch", and describes what's left: thread count bounded by memory, polling overshoot, and granted paths not counted.
  - `demo/microapp-sandbox/app/probe.py`: a scratch-limit check.
  - `CHANGELOG.md`.
  - The description of PR #441.
- Check:
  - The docs and contract tests pass.
  - **The Podman demo:** `demo/microapp-sandbox/run.sh on`, then `install.py` and `install.py system`, then `check.cjs`. Every row is OK for both apps (19 or 20 rows, up from 17). Then `run.sh off`. This starts a local container, so I'll ask before running it.
  - The PR description lists the new behaviour.
- Needs: S-3
- Done 2026-12-07: Podman demo (Linux 7.3, Landlock ABI 11): both apps 22 of 22 checks as expected, including fork blocked, thread allowed and the oversized file blocked. Each call ran in its own `scratch/calls/<server>-<hex>/1` folder. The rows grew to 22, not 19 or 20, because the probe already had 19. `run.sh off` restarts the demo with the sandbox off rather than stopping it, so the container was removed with `podman rm -f`. PR #441's description lists the new behaviour.

## Likely failures

1. **Something the framework needs forks.** Then the child fails during setup, before any app code. → Check: the full suite and every sandboxed test in S-1 run with the rule on, and `asyncio.run` and the default executor only use threads.
2. **The call folder can't be deleted:** an unwritable folder, or files still open in a killed child. → The `rmtree` error handler makes entries writable and retries, and files that are still open are unlinked anyway. → Check: `chmod 0` in S-2.
3. **A fork server is killed with SIGKILL and leaves its folder behind.** → The next fork server's start removes unlocked folders. → Check: the leftover-folder test in S-2.
4. **The walk is slow on a full folder.** → It stops at the first limit and never follows symlinks. → Check: the timing log in S-3.
5. **Two uvicorn workers, or two fork servers, share a scratch root,** and one deletes the other's live folder. → The locks in D-4 prevent that. → Check: the two-executor test in S-2.

## Not doing

- **pids cgroups and `RLIMIT_NPROC`:** cgroups need delegation, and the rlimit would count the service's own processes (D-2).
- **A separate limit on threads:** bounded by memory and CPU instead.
- **Real disk quotas** (XFS project quotas, a tmpfs per call): they need root or mounts, and the sandbox runs rootless.
- **Limits on granted `write_paths`** (D-8).
- **Memory-backed files** (`memfd_create`, `/dev/shm` if granted): that's memory, not disk. Worth its own follow-up.
- **Reporting scratch limits to the client as a 413 limit error:** the fork server can't safely add a frame to a child's half-written output. It's logged instead (D-6).
- **Keeping a per-release cache folder between calls:** use a `write_paths` grant (D-3).

## Decided while building

- **D-9: Call folders are numbered by a per-server counter** (`<server>/1`, `<server>/2`, …), not by pid. The fork server creates the folder before forking, when the pid isn't known yet, and the server's own folder already makes the name unique. (Claude)
- **D-10: A server folder with no lock file is deleted only once it's over 60 s old.** A server creates its folder a moment before its lock file, and a server starting at that same moment mustn't delete it. A crash in that moment leaves a folder that the next server start after 60 s removes. (Claude)
- **D-11: A non-numeric value from the environment fails with the shared integer parser's message** (`invalid literal for int()`), which doesn't name the setting. Every integer setting behaves this way; changing that parser is outside this plan. A non-positive value, or any bad value passed in code, gets "`<setting>` must be a positive integer". (Claude)
- **D-12: The executor checks the limits when it's created,** not when its first fork server starts, so a bad value fails at startup. (Claude)
- **D-13: A killed call's log line names its folder by number only** (`"folder": "3"`), not by full path, so worker logs don't record the store's layout. (Claude)
