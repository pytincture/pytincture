# Binary BFF downloads to a file (#452)

Status: approved 2026-12-21

Browser code gets a supported way to call a BFF method and save its binary response to a file the
user picks. Bytes go from the network to the file in chunks: never decoded as text, never held whole
in memory, never passed through Python. A short, interrupted or refused transfer is never reported
as saved. Needed by host apps whose backends produce large CSV, JSON or XLSX exports.

The first consumer is a portable Pyodide bundle on `trusted-thread`. Its download method returns a
`Response` subclass with an empty body whose `__call__` sends an inner `StreamingResponse` (with
`Content-Length`, `Content-Disposition: attachment`, `application/octet-stream`) or a `JSONResponse`
error. Its errors are `{"error_code": "...", "message": "..."}`, always with status 200.

## Today

- **Portable browser client** (`pytincture/frontend/browser-runtimes.js`):
  - `bffRequest` (about line 205) builds the URL, same-origin credentials and `X-CSRF-Token`.
  - `createBffCaller` parses JSON. `createBffStreamCaller` decodes text. Neither can carry binary.
  - `browser_templates/host.js.txt` exposes them as `pytinctureBrowserBff`, `...Sync`, `...Stream`.
- **Replay tokens:** a portable app's page refuses to load when `ENABLE_BFF_REPLAY_TOKENS` is on
  (422, `app.py` about 7945). The two can't be combined today, and this changes nothing there.
- **What a BFF method can return** (`app.py`, `_bounded_bff_result` and `class_call`), in
  `trusted-thread`:
  - `Response(bytes)`: works, with a length; the whole file is in server memory, up to
    `BFF_RESULT_MAX_BYTES`.
  - A `Response` subclass with an empty body and its own `__call__`: passes straight through.
    Only `.body` is size-checked, then FastAPI runs the object. The inner headers reach the browser.
    The BFF slot and call timeout end when the method returns, so no BFF limit covers the body.
  - `StreamingResponse`: works, but `as_streaming_response` (`backend/streaming.py`) removes
    `Content-Length`. The stream byte, item and time limits end the body *normally*, so a truncated
    export looks finished.
  - `FileResponse`: 500 "Unsupported BFF response type".
  - `@bff_stream(raw=True)` yielding bytes: works, no length.
- An exception from the source after the headers isn't caught: the connection breaks.
- No middleware compresses or buffers responses. The service worker doesn't touch BFF calls.
- In `isolated-process` and `sandboxed-process` no binary response with a length is possible.
  Live microapps use a different client (`frontend/microapps.js`).

Must not change: existing callers, stream framing, CSRF, sign-in and origin checks.

## Decisions

- **D-1: One JavaScript function does the transfer.** `createBffDownloadCaller(config)` in
  `browser-runtimes.js`, built on the existing `bffRequest`, exposed as
  `pytinctureBrowserBffDownload` by `host.js.txt`. No second copy of the CSRF or URL code. (user)
- **D-2: The picker opens first, synchronously.** The function calls `showSaveFilePicker` before any
  `await`, then sends the request. The caller must call it directly from the click handler. (user)
- **D-3: No length, no download.** A response without one is refused as `invalid-response` before
  anything is written. (user)
- **D-4: Success needs all of:** status 200, the expected media type, no `Content-Encoding` except
  `identity`, and a `Content-Length` that is a plain decimal safe integer. Redirects are refused
  (`redirect: "error"`). (user)
- **D-5: Telling a JSON export from a JSON error.** If the expected type isn't JSON, any JSON
  response is an error. If it is `application/json`, the response must also carry
  `Content-Disposition: attachment`, and anything else is an error. (Claude)
- **D-6: App errors come back as a code only.** A JSON error body is read up to 64 KiB. If it is an
  object whose `error_code`, or else `code`, is a string matching `^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$`,
  the result is `app-error` with that string as `appCode`. Nothing else from the body is returned.
  Cost if wrong: an app with another field name gets `app-error` with no `appCode`. (user)
- **D-7: The result never rejects.** Every outcome, including a bad argument, is a result object. (user)
- **D-8: No fallback.** Without a secure context or `showSaveFilePicker`, the result is
  `unsupported`, and no request is sent. In practice: desktop Chromium browsers over HTTPS or
  localhost. (user)
- **D-9: The commit point is `writable.close()`.** Once it starts, `cancel()` returns `false` and
  the result is whatever `close()` gives. Before it, cancelling aborts the request and the temporary
  file. (Claude)
- **D-10: The pass-through of a `Response` subclass is supported and pinned by tests.** BFF limits
  don't cover its body; the docs say so. Cost if wrong: maintainers may prefer to bound it, which
  would break the first consumer. (Claude; Q-1)
- **D-11: A directly returned `StreamingResponse` keeps a valid declared length.** Over the method's
  `stream_max_bytes` it gets a 413 before any body. A source or limit that ends it short then breaks
  the connection. Cost if wrong: apps declaring a wrong length today start failing. (Claude; Q-2)
- **D-12: The filename comes from the app.** The server's `Content-Disposition` filename is ignored.
  (user)
- **D-13: No checksum check.** Browsers have no streaming SHA-256. (user)

## Open questions

- **Q-1 (Stephen):** Is D-10 a contract you want to support? Doesn't block: S-2 only adds tests.
  Accepted by the user 2026-12-22 (D-22); Stephen can still object in review.
- **Q-2 (Stephen):** Is D-11 acceptable for `StreamingResponse` results? S-3 is built; it can be
  dropped from the PR without affecting the rest.
  Accepted by the user 2026-12-22 (D-22); Stephen can still object in review.

## Steps

### [x] S-1: The browser download function and its bridge
- Files: `pytincture/frontend/browser-runtimes.js`, `pytincture/browser_templates/host.js.txt`,
  `pytincture/frontend/tests/browser-runtimes.test.mjs`
- Interfaces:
  - `createBffDownloadCaller(config)(module, className, method, args, options)` returns
    `{result: Promise, cancel(): boolean}` at once
  - `options`: `{filename, contentType, method = "POST", timeoutSeconds, onProgress}`
  - `result`: `{status: "completed" | "cancelled" | "failed", code, appCode, httpStatus, bytes, cleanedUp}`
  - `code` for failures: `unsupported`, `invalid-request`, `sign-in-required` (401),
    `permission-denied` (403), `not-found` (404), `expired` (410), `server-error` (other statuses),
    `app-error`, `invalid-response`, `size-mismatch`, `interrupted`, `save-failed`
  - `onProgress(receivedBytes, totalBytes)`
  - `globalThis.pytinctureBrowserBffDownload(module, className, method, payloadJson, optionsJson, onProgress)`
- Values:
  - Filename: 1 to 200 characters, no path separators, control or bidi characters, no leading or
    trailing dot or space, no Windows reserved names. A bad one is `invalid-request`, not repaired.
  - Writes at most 1 MiB at a time, each awaited before the next read.
  - Progress at most every 100 ms, plus the last. An `onProgress` that throws doesn't stop the transfer.
  - Waits for headers as long as `callBff` does, then fails after 60 s with no data.
- Check: `npm test` in `pytincture/frontend`. One test per `code`, plus: JSON error with status 200
  (`error_code` and `code`), picker dismissed, cancel before headers, mid-body and during `close()`,
  one byte short, one byte over, `Content-Encoding: gzip`, `abort()` failing (`cleanedUp: false`),
  the picker called before the first `await`, and the bridge in `host.js.txt`. Only a full transfer
  gives `completed`.
- Needs: nothing
- Ticket: #453
- Done 2026-12-21: `npm test` → 101 passed, 18 of them new in `tests/bff-download.test.mjs`.

### [x] S-2: The `Response` pass-through is pinned by tests
- Files: `tests/test_bff_binary_download.py` (new)
- Check: `uv run --frozen python -m pytest -q -p no:cacheprovider tests/test_bff_binary_download.py`,
  over a real Uvicorn socket: an empty-body `Response` subclass sends its inner length, headers and
  bytes `00`-`ff` unchanged; an inner `JSONResponse` arrives as JSON; a source that raises mid-body
  makes the client fail; the BFF slot is free afterwards.
- Needs: nothing
- Ticket: #454
- Done 2026-12-21: `tests/test_bff_binary_download.py` → 3 pass-through tests passed, no server change needed.

### [x] S-3: A streamed BFF response keeps its declared length
- Files: `pytincture/backend/streaming.py`, `pytincture/backend/app.py`,
  `tests/test_bff_binary_download.py`
- Interfaces: a method returns `StreamingResponse(chunks, media_type=..., headers={"Content-Length": "<n>"})`
- Values: over the limit → 413 with the usual limit headers for `BFF_STREAM_MAX_BYTES`. A malformed
  length is dropped, as now.
- Check: the full suite, `uv run --frozen python -m pytest -q -p no:cacheprovider`. New tests over a
  real socket: length and bytes arrive unchanged; a short source makes the client fail; too large
  gets 413 and frees the BFF slot. Each fails on the old code.
- Needs: S-2 (same test file)
- Ticket: #455
- Done 2026-12-21: full suite → 1725 passed, 12 skipped. The 5 new streamed-length tests failed on the old code; the file passed 5 runs of 5.

### [x] S-4: Works in real browsers against a real BFF
- Files: `pytincture/frontend/e2e-tests/pytincture.spec.mjs`, `tests/e2e_apps/e2e_data.py`
- Check: the e2e suite passes. The page imports `browser-runtimes.js`, as the existing transport
  test does. Chromium: a multi-megabyte file from a method written in the pass-through pattern
  matches by SHA-256; an app error gives `appCode`; a wrong CSRF token fails safely. Playwright
  can't drive the native picker, so it's replaced by a handle from the browser's private file
  system, which has the same writable stream. Firefox and WebKit: `unsupported`, no request sent.
- By hand, once: the real save dialog in Chrome, including cancelling midway over an existing file.
- Needs: S-1, S-2
- Ticket: #456
- Partly done 2026-12-21: the new test passes in Chromium (whole e2e suite: 16 passed) and Firefox.
  Still to do: WebKit, which can't start on the development machine and runs in CI, and the
  check by hand of the real save dialog.
- Done 2026-12-22: WebKit passed in CI on pull request #458. By hand in headed Chromium with the
  system save dialog, download slowed to 10 MB/s: 3 MB and 300 MB saves `completed`; JSON error
  `app-error` with `appCode`; server breaking midway `interrupted` at 12.5 MB; cancel at 19.7 of
  300 MB `cancelled`, `cleanedUp: true`, no partial or swap file left. The file chosen for
  replacement was left empty (D-21).

### [x] S-5: Documented, in the public contract, and built
- Files: `contracts/public-api-v1.json`, `tests/test_contracts.py`, `docs/public-api.md`,
  `docs/bff-guide.md`, `docs/browser-runtimes.md`, `docs/contracts/bff-v1.md`, `CHANGELOG.md`,
  `pytincture/frontend/dist/` and `integrity/` (generated)
- Values: the docs say which browsers work, what each way of returning a file is bounded by, that a
  streamed download holds a BFF slot and needs `@bff_limits` above 50 MiB or 300 s, that proxies
  mustn't compress the response, that portable apps must be rebuilt to get the bridge, and how to
  release Python callback proxies after `result`.
- Check: full Python suite and `npm test` pass; `npm run build` leaves no uncommitted changes; a wheel
  built from the branch, in a clean venv, builds a portable app whose host file has the bridge.
- Needs: S-1 to S-4
- Ticket: #457
- Done 2026-12-21: full suite → 1726 passed, 12 skipped; `npm test` → 101 passed; a second
  `npm run build` changed nothing more; a wheel in a clean venv built a portable bundle whose
  `host.js` has the bridge.

## Likely failures

1. A proxy compresses the export and drops the length → `invalid-response` → S-1.
2. The click handler awaits something first → the picker refuses → `failed`, not a hang → S-1.
3. Streamed export larger than 50 MiB → 413 before any body, nothing saved → S-3.
4. The picker leaves an empty file behind after a failure → never deleted automatically, because it
   may be one the user chose to replace; documented → S-4 by hand, S-5.
5. The transfer outlives the session → sign-in is checked at the start, so it finishes → S-4.

## Not doing

- A Blob or in-memory fallback, resuming, range requests, a checksum check.
- Replay tokens for portable apps, `FileResponse` results, isolated and sandboxed modes, live
  microapps (`context.downloadBff`).
- The widgetset wrapper and the host app's screens. They live in other repos and need a release
  with this in it first.

## Decided while building

- **D-14: `options.idleTimeoutSeconds`, default 60.** The stall limit is an option, so it can be
  tested and so slow backends can raise it. Cost if wrong: one more option to keep. (Claude)
- **D-15: The filename rule also refuses `: * ? " < > |`.** Windows can't save them. (Claude)
- **D-16: Cancelling stops a pending read at once,** without waiting for the network layer to
  report the abort. (Claude)
- **D-17: Found while testing: without a declared length, a source that raises after the headers
  ends the response cleanly.** The server logs the error, but the client gets status 200 and a
  complete-looking short body. This is how streams behaved before this work. Only a declared
  length makes the failure visible, which is what D-3 and D-11 rely on. The "Today" line saying
  the connection breaks is true only with a length. (Claude)
- **D-18: The pass-through keeps the inner headers except `Cache-Control`,** which the security
  middleware sets to `private, no-store, max-age=0`. (Claude)
- **D-19: The integrity manifest is regenerated with S-1's script change,** not left to S-5, so
  the suite stays green between steps. (Claude)
- **D-20: S-5 was built before S-4 was fully checked.** S-4 waits only on WebKit in CI and the
  check by hand; neither affects the docs or the built files. (Claude)
- **D-21: A cancelled or failed save over an existing file leaves that file empty.** Seen in the
  check by hand: the old contents are gone and only a 0-byte file remains. Nothing in the save
  dialog API lets the page keep or restore them, so the guide now says so and tells apps to warn.
  Cost if wrong: none in code; the guide's wording changes. (Claude)
- **D-22: Both open questions are accepted.** The lazy `Response` pass-through (D-10) is a
  supported contract, and a declared `Content-Length` stays on `StreamingResponse` results (D-11).
  Cost if wrong: D-11 can be taken out of the PR on its own; D-10 only has tests. (user, 2026-12-22)
- **D-23: A body longer than its declared length breaks the connection, like a short one.** Kept
  as it is, with a test and a line in the changelog, contract and guide: a method that declares a
  wrong length used to work and now fails. Cost if wrong: drop the header when the body exceeds it,
  which hides the error again. (Claude, code review of #458)
- **D-24: A response refused with 413 still runs its background task.** Before lengths were kept,
  an oversized body was cut short and the task ran, and it is often the cleanup for a temporary
  file. A task that raises is logged and the 413 stands. A sync iterable inside the response can't
  be reached to close it; it closes when the response is dropped. Cost if wrong: a task meant only
  for success runs after a refusal. (Claude, code review of #458)
- **D-25: The bridge reports `unsupported` when the runtime has no download caller.** A browser can
  hold an older cached `browser-runtimes.js` next to a new `host.js`, and the bridge must not
  throw. The caching of the runtime file itself is unchanged. (Claude, code review of #458)
