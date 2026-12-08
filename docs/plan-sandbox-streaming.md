# Streaming BFFs in the microapp sandbox

Status: built 2026-12-07 (approved the same day)

`@bff_stream` methods work in the `sandboxed-process` mode (#430), with the behaviour they have today. Each `yield` reaches the browser while the generator is still running, and a normal finish closes the HTTP response. App code still uses `@bff_stream` and `yield`, sync or async. Stephen asked for this on #430 (2026-12-07). Today a stream in isolated or sandboxed mode gets HTTP 501.

## Today

- **Trusted streaming:**
  - `pytincture/backend/app.py` (BFF call path, around line 4650) calls the method and hands the generator to `as_streaming_response` (`backend/streaming.py:508`).
  - Inside that, `limited_async_stream` / `limited_thread_stream` enforce `BFF_STREAM_MAX_SECONDS`, `_IDLE_TIMEOUT_SECONDS`, `_MAX_BYTES` and `_MAX_ITEMS`.
  - `BoundedStreamingResponse` enforces `BFF_STREAM_WRITE_TIMEOUT_SECONDS`.
  - The per-method values come from `@bff_limits` (`limits.stream_*`).
  - A limit or a timeout ends the stream normally. An exception from the generator aborts the response.
  - `request.state.bff_stream_owns_slot` keeps the app-level BFF slot until the stream finishes.
- **Isolated and sandboxed calls:** `app.py:4577` returns 501 for streams. Otherwise it builds an `IsolatedBFFInvocation` and calls `BFF_ISOLATED_EXECUTOR.execute`.
  - The executor (`backend/execution.py`) starts one child through `_start_child`. The sandboxed version gets the child from the fork server (`backend/sandbox.py`, `SandboxForkServer.launch`).
  - The child runs `_isolated_worker`, which sends one `PTB1` frame: `O`, `L` or `F`.
  - Admission is `_acquire` / `_release` (`BFF_ISOLATED_MAX_CONCURRENCY`, `_MAX_PER_USER`).
  - The fork server kills a child at its `deadline`.
- **Microapp path:** browser → host proxy (`microapps/host.py:248`) → the release's worker (`microapps/worker.py`, `create_app` in sandboxed mode) → sandboxed child.
  - The proxy already forwards response chunks as they arrive (`aiter_raw`).
  - The proxy doesn't watch for the browser disconnecting.
- **Browser:**
  - The microapp context (`frontend/microapps.js:312`) has `callBff` but no `streamBff`.
  - The generated microapp bridge (`microapps/browser_wheel.py`, `_BRIDGE`) has a `Stream` class that raises.
  - The wheel builder rejects stream methods (`browser_wheel.py:197`).
  - The normal app path already has `createBffStreamCaller` (`frontend/browser-runtimes.js:284`) and the Python `Stream` iterator (`browser_templates/bff.py.txt`).
- **Must not change:** trusted-mode streaming, the NDJSON and raw wire formats, and ordinary (non-stream) isolated and sandboxed calls.

## Decisions

- **D-1: One child per stream, kept for the stream's whole life.** The child holds one admission slot (`BFF_ISOLATED_MAX_CONCURRENCY` and per-user) until the stream ends. A slow stream ties up a slot for as long as it runs, which is also how the app-level BFF slot works today. (Stephen)
- **D-2: The child serializes; the host counts, checks and forwards.**
  - The child encodes each item with `serialize_stream_item`, using the method's stream limits, and sends the bytes.
  - The host never deserializes child data. It forwards the bytes unchanged through `as_streaming_response` in raw mode, and that mode is what counts items and bytes and applies the time limits.
  - The child is untrusted, so the host's count is the one that matters; the child's checks only stop it early.
  - The cost: depth limits are checked in the child only. A child that skipped them can only send deeply nested JSON to its own browser code. (Claude)
- **D-3: Frame protocol.** New `PTB1` statuses on the existing connection, with the same length-prefixed framing:
  - `S`: started. The method returned an iterator; no payload.
  - `I`: one item; the payload is the serialized record.
  - `E`: normal end.

  `L` and `F` keep their meaning. Before `S`, the existing call timeout and HTTP errors apply (504, 503, 413, 500). After `S`, only the stream limits apply. (Claude)
- **D-4: How the host checks frames.**
  - Each `I` frame must fit within the remaining `BFF_STREAM_MAX_BYTES` and 8 MiB (the browser's record cap), plus the header.
  - In NDJSON mode it must be valid UTF-8, end with exactly one `\n`, and contain no other newline.
  - A frame that breaks a rule is treated like a crash (D-5). The host doesn't parse the JSON. (Claude)
- **D-5: Crash and normal finish are told apart, and a crash looks like a crash.**
  - `E`: the stream completes normally (`bff.stream.finish reason=complete`).
  - End of file without `E`, an `F` frame, a bad frame, or the child exiting: logged as `reason=failed`, and the host raises inside the stream, so the response is aborted. The browser's `async for` then raises, as when a trusted generator raises today.
  - A limit or timeout ends the response normally, as it does today. (Claude)
- **D-6: Backpressure comes from pulling.** The host reads the next frame only when the response asks for the next item. A slow browser leaves the socket full and the child blocked in `send`; nothing is queued in host memory. (Claude)
- **D-7: Cleanup on every exit path.** The stream iterator's `aclose()`, which runs on normal end, limit, timeout, disconnect or error, does all of this:
  - closes the connection
  - sends SIGTERM to the child, then SIGKILL after 1 s
  - reaps it without blocking the event loop
  - releases the admission slot

  It runs exactly once. (Stephen)
- **D-8: The child's deadline covers the stream.**
  - For a stream, the fork server's `deadline` is the remaining call time, plus the method's `stream_max_seconds`, plus 5 s of grace.
  - The host enforces the precise limits. The deadline is only the backstop if the host dies.
  - The CPU limit (`BFF_ISOLATED_CPU_SECONDS`, an `RLIMIT_CPU`) still covers the whole child, so a CPU-heavy stream ends at 30 CPU-seconds by default. That's documented and linked to #436 rather than changed here. (Claude)
- **D-9: `isolated-process` mode gets streaming too.** It shares the executor and worker code, so a stream behaves the same with or without the sandbox. The cost is a larger test matrix. (Claude; Q-1)
- **D-10: The host proxy watches for the browser disconnecting.**
  - `microapps/host.py` watches `receive()` for `http.disconnect` while it forwards a response, and closes the upstream request to the worker when that happens. The worker's `StreamingResponse` then sees the disconnect and D-7 runs.
  - Without this, a BFF that is waiting between items keeps its child until the idle timeout. (Claude)
- **D-11: Return values the sandbox can't stream are refused.**
  - A `@bff_stream` method returning a Starlette `StreamingResponse` gets `F` from the child, which becomes a 500 before `S`, because the object can't cross processes.
  - Other non-iterator values are wrapped as `as_streaming_response` does today: a `str`, `bytes`, `dict` or other non-iterable becomes one item. (Claude)
- **D-12: The browser reuses the existing stream reader.**
  - The line-splitting reader in `createBffStreamCaller` moves into a shared `readBffStream(response, {raw}, abort)` in `browser-runtimes.js`.
  - `microapps.js` imports it for `context.streamBff(module, className, method, args, kwargs, {raw})`, which uses the same versioned `classcall` URL, CSRF header and envelope rules as `callBff`.
  - The microapp bridge's `Stream` matches `browser_templates/bff.py.txt`, but calls `_context.streamBff`. (Claude)

## Open questions

- **Q-1 (Stephen):** is it OK that `isolated-process` mode gets streaming too (D-9)? It costs nothing extra in the code. Nothing waits for the answer. If he says no, S-3 keeps the 501 for that mode.

## Steps

### [x] S-1: The child sends a stream as frames
- Files:
  - `backend/execution.py`: `_isolated_worker`, plus a new `_stream_worker` path chosen by `invocation.operation["stream"]["enabled"]`
  - `tests/test_isolated_streaming.py` (new)
- Interfaces:
  - The new `PTB1` statuses `S`, `I` and `E` (D-3).
  - `IsolatedBFFInvocation` gains `stream_limits: dict | None`, holding `max_bytes`, `max_items` and `max_depth`, plus `raw: bool`.
- Values: the per-item cap is `min(remaining stream bytes, 8 MiB)`. Sync generators run directly. Async generators run under one `asyncio.run`, which closes the generator in `finally`.
- Check: `uv run python -m pytest tests/test_isolated_streaming.py -q`, which drives `_isolated_worker` over a real `multiprocessing.Pipe` and covers:
  - a sync and an async generator: `S`, `I`, `I`, `E`, with the same bytes as `serialize_stream_item`
  - raw `str` and raw `bytes`
  - a raise after one item gives `I` then `F`
  - item and byte limits stop the child early with `L`
  - a `StreamingResponse` return gives `F` before `S`
- Needs: nothing
- Done 2026-12-07: `pytest tests/test_isolated_streaming.py` → 9 passed (sync and async, raw `str`/`bytes`/empty, a split 2 MiB item, failure after one item, item and byte limits, a `StreamingResponse` refused, a plain value as one item). Existing isolated and sandbox tests: 15 passed.

### [x] S-2: The host turns a child into a bounded async stream
- Files:
  - `backend/execution.py`: `ProcessIsolatedBFFExecutor.open_stream`, inherited by `SandboxedBFFExecutor`
  - `tests/test_isolated_streaming.py`
- Interfaces: `async def open_stream(invocation) -> IsolatedBFFStream`.
  - It acquires the slot, starts the child and waits for `S` within `invocation.wall_time_seconds`.
  - It raises `IsolatedExecutionRejected`, `IsolatedExecutionTimeout`, `BFFResultLimitExceeded` or `IsolatedExecutionFailed` before `S`.
  - `IsolatedBFFStream` is an async iterator of `bytes` with `aclose()` (D-7).
  - Frames are read on the event loop with `loop.add_reader` on the connection's file descriptor, not one thread per stream.
- Values: frame checks (D-4); termination is SIGTERM, then SIGKILL after 1 s.
- Check: the pytest file also covers:
  - a crash mid-stream raises `IsolatedExecutionFailed` (and so does end of file without `E`)
  - `aclose()` while the child is blocked in `send` or `sleep` leaves no child process within 2 s and frees the slot (`active_users` is empty)
  - oversized and multi-line frames count as failures
  - a child that never sends `S` times out with the call timeout
- Needs: S-1
- Done 2026-12-07: `pytest tests/test_isolated_streaming.py` → 24 passed, 4 runs in a row. Covered: records and split items reassembled; a child limit ends normally with the violation reported; a crash (`F`, or `os._exit`) raises; `aclose()` stops a child blocked in `send` or `sleep` within 2 s, twice in a row, freeing the slot and leaving the semaphore at full capacity; a slow setup times out with the call timeout; six kinds of bad frames and a missing `E` count as a crash.

### [x] S-3: The BFF route streams in isolated and sandboxed modes
- Files:
  - `backend/app.py`: replace the 501 at line 4577 with `open_stream` plus `_as_streaming_response`, using raw passthrough and the operation's media type, with `bff_stream_owns_slot` as today
  - `backend/sandbox.py`: the stream deadline (D-8) in `launch`
  - `tests/test_isolated_streaming.py`
- Values: the response headers and media type match trusted mode. `reason=failed` is logged for crashes (D-5).
- Check: HTTP tests with `TestClient` in `isolated-process` mode, using the same streaming BFF in each mode:
  - **Parity:** NDJSON and raw bodies are byte-identical to trusted mode.
  - **Timeouts:** the stream stops at `BFF_STREAM_MAX_SECONDS` and the idle timeout, and the child is gone afterwards.
  - **Limits:** `@bff_limits(stream_max_items=2)` ends after two items.
  - **Disconnect:** closing the client early leaves no child.
  - **Ordinary calls:** a non-stream call still returns JSON.

  The same tests run in `sandboxed-process` mode when `landlock_abi() > 0`, and are skipped with that reason otherwise. Then the full suite: `uv run python -m pytest -q` passes.
- Needs: S-2
- Done 2026-12-07: 17 HTTP tests in `tests/test_app.py` (parity for NDJSON sync and async, raw, and `stream_max_items=2`; idle and maximum timeouts; a crash; an early disconnect leaves no child; an ordinary call still works), each in `isolated-process` and `sandboxed-process` (this machine has Landlock ABI 11, so none skipped), 3 runs in a row. The old test that expected the 501 now expects the stream. Full suite: 1571 passed, 1 skipped.

### [x] S-4: The host proxy closes upstream when the browser goes away
- Files:
  - `microapps/host.py` (D-10)
  - `tests/test_live_microapps.py`
- Check: a test drives a live worker whose stream BFF yields one item and then waits. The ASGI client disconnects after the first chunk. Within 2 s:
  - the worker's child has exited
  - the next ordinary call from that release succeeds
- Needs: S-3
- Done 2026-12-07: `test_a_browser_leaving_mid_stream_stops_the_sandboxed_child` (sandboxed worker, raw ASGI disconnect after `"first"`): the child is gone within 2 s and `read` still returns 42; 3 runs in a row. Against the old proxy the same test hangs until its 10 s timeout. Full suite: 1572 passed, 1 skipped.

### [x] S-5: Generated microapp proxies can consume streams
- Files:
  - `frontend/browser-runtimes.js` (`readBffStream`)
  - `frontend/microapps.js` (`streamBff`)
  - `microapps/browser_wheel.py` (bridge `Stream`; remove the stream rejection, but keep the POST requirement)
  - `frontend/tests/microapps.test.mjs`
  - `tests/test_microapp_browser_wheel.py`
  - the regenerated `frontend/dist/*` bundles and integrity manifest (`generate-integrity-manifest.mjs`), never edited by hand
- Interfaces: `context.streamBff(module, className, method, args = [], kwargs = {}, {raw} = {})` returns the same `{next, close}` reader as `createBffStreamCaller`.
- Check:
  - `npm test` in `pytincture/frontend`: `streamBff` splits NDJSON, passes raw text through, and closes the fetch when the reader closes.
  - pytest: a wheel with a stream method builds, and its stub uses the bridge's `Stream`.
  - The `existing release` and `contracts` tests still pass.
- Needs: nothing (it can be built in parallel with S-1 to S-4)
- Done 2026-12-07: `npm test` → 83 passed, including a new `streamBff` test (NDJSON split across chunks, raw text, close aborts the fetch and cancels the body exactly once, 404 aborts, bad target refused). pytest: `test_generated_proxies_stream_through_the_bridge` builds a wheel with an NDJSON and a raw stream method, checks the stub imports the bridge's `Stream`, and drives both through a live worker. The GET-only refusal still holds. Bundles and `integrity/pytincture-1.0.4.json` regenerated with `node build.mjs` and `generate-integrity-manifest.mjs`. Full suite: 1573 passed, 1 skipped.

### [x] S-6: End-to-end in real Pyodide with a sandboxed wheel
- Files:
  - `tests/live_microapp_server.py`: a second, sandboxed manager (`LiveMicroappManager(..., sandbox=True)`) and its app, plus test-only endpoints that set and read gate files in the release's scratch folder
  - `tests/test_live_microapps.py` (`artifacts`): a stream app whose BFF yields `"first"`, writes `waiting`, polls for `go`, yields `"second"` and finishes. A second method in the same class is an ordinary JSON call.
  - `frontend/e2e-tests/live-microapps.spec.mjs`: a new test
- Check: `npx playwright test --config playwright.microapps.config.mjs`, as run by CI's "Live microapp browser and BFF acceptance" job. The test:
  1. installs while the page is open
  2. sees `first` rendered while `waiting` exists and `go` doesn't
  3. sets `go`
  4. sees `second` and the stream finishing
  5. **early close:** opens the stream again and closes it after `first`; within 2 s no child of that worker remains (the fixture checks the PIDs the child wrote to scratch)
  6. makes an ordinary JSON call that returns its value

  The fixture logs the Landlock ABI, and the test fails, rather than skipping, if the sandbox is unavailable.
- Needs: S-3, S-4, S-5
- Done 2026-12-07: `npx playwright test --config playwright.microapps.config.mjs` → 2 passed, 4 runs in a row (Landlock ABI 11 here). The stream app's browser wheel comes from the real `build_browser_wheel`, so the bridge's `Stream` runs in real Pyodide. Against the proxy from before S-4, step 5 fails (three children still running after 2 s). Not yet run in CI: the spike branch has no PR, and CI runs only on PRs, `main` or a manual dispatch. Full pytest: 1573 passed, 1 skipped.

### [x] S-7: Docs and changelog
- Files:
  - `docs/bff-guide.md`: streaming in isolated and sandboxed modes; the CPU limit (D-8, #436); what a crash looks like
  - `docs/live-microapps.md`: streaming microapps
  - `CHANGELOG.md`
  - `demo/microapp-sandbox/README.md`: streaming is no longer a known gap
  - a status comment on #430
- Check: the docs tests and `tests/test_contracts.py` pass; the #430 comment is posted.
- Needs: S-6
- Done 2026-12-07: `bff-guide.md` (a new section, "Streams in isolated and sandboxed modes"), `production-deployment.md` (it said isolated mode doesn't stream), `live-microapps.md` (`streamBff` and generated stream proxies), the demo README and `CHANGELOG.md`. Docs and contract tests: 14 passed. Full suite: 1573 passed, 1 skipped. The #430 comment follows this commit.

## Likely failures

1. **A child is blocked writing to a full socket when the browser leaves:** `aclose()` must still kill it, because it doesn't wait for a reply. Covered in S-2 (`aclose()` while blocked in `send`).
2. **The browser disconnects while the BFF waits between items:** nothing is written, so neither the worker nor the child notices until the idle timeout. Fixed by D-10, checked in S-4 and S-6 (cleanup within 2 s).
3. **A proxy or middleware buffers the response, so `first` only arrives at the end:** S-6 shows `first` while the BFF is still waiting, so buffering anywhere on the path fails the test.
4. **The CI runner has no Landlock or libseccomp:** the sandboxed e2e fails with the ABI it logged (S-6), and the sandboxed HTTP tests skip with the reason (S-3). If that happens, add an open question about CI rather than weakening the e2e.
5. **Two `aclose()` calls race (disconnect plus timeout):** the slot is released twice, or a reused child is killed. `aclose()` runs once (D-7). S-2 calls it twice and checks `active_users`.

## Not doing

- Streaming over MCP, or from Lambda.
- A separate CPU limit for streams (#436 covers it).
- Returning Starlette `StreamingResponse` objects from isolated or sandboxed BFFs (D-11).
- Synchronous iteration of streams in browser code. Generated proxies stay `async for`, as today.
- The other open questions in #430 (kernels, runtimes, declared access, network and so on).

## Decided while building

- **D-13: Items larger than one frame are split.** A frame carries at most 1 MiB. A larger record goes as `J` frames (more of this item follows) and a final `I`. The host counts an item at `I` and counts bytes on every frame. An empty raw item is one empty `I` frame. Without this, a raw item over the cap would behave differently from trusted mode, and the browser's 8 MiB NDJSON cap still applies on its own side. If this is wrong, it's one more status to handle; the frame protocol doesn't otherwise change. (Claude)
- **D-14: Termination reuses the existing helper.** `_terminate_and_reap_process` sends SIGTERM and then SIGKILL after 0.5 s, not the 1 s written in D-7, so ordinary and stream calls share one cleanup path. (Claude)
- **D-15: The frame reader checks that the child is alive every 0.5 s while waiting.** A dead child whose socket stays open elsewhere, such as in the fork server, would otherwise keep a stream open until the idle timeout. (Claude)
- **D-16: `aclose` signals the child before its first await.** On a disconnect the response task is already cancelled, and anyio cancels every later await in it. So `aclose` sends SIGTERM straight away and hands the reap (and SIGKILL, if needed) to `run_in_executor`, which runs even if the task never resumes. The slot is freed when the reap finishes. The S-3 disconnect test found this: the first version left the child running. (Claude)
- **D-17: A crash surfaces exactly like a trusted generator that raises.** The response is cut off and the test client sees the same exception type. Nothing about the error leaves the child, and the finish log says `reason=failed`. The stream wrapper in `app.py` moved above the isolated branch so both modes share it; it is told about the child so it can report `failed` and the child's own limit violations. (Claude)
- **D-18: `readBffStream` lives in `microapps.js`, not `browser-runtimes.js`.** The service worker precaches `microapps.js` but not `browser-runtimes.js`. If `microapps.js` imported the reader, an offline microapp page could no longer load. So `browser-runtimes.js` imports it from `microapps.js` instead, and the behaviour is the same in both places. (Claude)
- **D-19: Raw microapp streams have no item boundaries,** as in trusted mode: two raw items can reach the browser as one chunk. NDJSON keeps one value per item. The bridge test checks only the joined raw text. (Claude)
- **D-20: The sandboxed e2e has its own manager and page.** `live_microapp_server.py` nests a second host (`/_sandboxed`, `sandbox=True`) around the first, and `/sandboxed` is the same platform page pointed at that catalog. The existing unsandboxed test is unchanged. The stream app publishes `feedFull`, `feedEarly` and `feedOrdinary` on `globalThis` so the test can run each step on demand. (Claude)
- **D-21: Startup is bounded and cleaned up as one step** (Stephen's review on #441).
  - The call timeout now starts before the launch, so launching the child and waiting for it to start share one deadline. Before, the full timeout began only after the launch finished, which could itself take up to the fork server's 30 s `start_timeout`.
  - Launches run in their own thread pool, `_LAUNCH_THREADS`. If the call is cancelled or times out during a launch, a cleanup job is queued behind that launch. When the launch ends, the job stops and reaps any child it started, and only then frees the slot. Before, the slot was freed straight away and the child was left running.
  - While the stream is opening, the route also waits for the browser's `http.disconnect` and cancels the open if it comes first, answering 400. MCP calls are not watched: their fake `receive` sends a disconnect right after the body.
  - Tests in `tests/test_isolated_streaming.py` cover a slow launch, a cancellation during a launch, and a disconnect during startup. Each fails on the earlier code.
  - If this is wrong, a slot can be held until a launch that has already been given up on finishes: at most `start_timeout`.
  - (Claude)
- **D-22: The live host watches for a disconnect from the end of the request body** (Stephen's second review on #441).
  - `create_microapp_host` used to start listening only after the worker's response headers arrived. Now `body()` sets an event once it has read the last request message, and from that point the watch races the upstream `client.send`.
  - If the browser leaves before the headers come, the send is cancelled. That drops the worker connection, the worker sees its own client disconnecting, and D-21 stops the child.
  - Until the body is read, `body()` alone calls `receive()`, so the two never compete for messages. The same watch then carries on through forwarding, so the mid-stream case works as before.
  - Test: `tests/test_live_microapps.py::test_a_browser_leaving_before_headers_stops_the_child_and_frees_its_slot`, through the versioned route with a real sandboxed worker that has one isolated slot. On the earlier code it times out.
  - (Claude)
