# Backend-for-frontend guide

A BFF class keeps trusted Python on the server while generated browser Python
uses the same class-shaped API over HTTP.

```python
from pytincture.dataclass import (
    backend_for_frontend,
    bff_http_methods,
    bff_limits,
    bff_policy,
    bff_stream,
)

@backend_for_frontend
class Reports:
    def __init__(self, _user):
        self._user = _user

    @bff_http_methods("GET")
    @bff_policy(role="reader")
    def status(self):
        return {"ready": True, "email": self._user["email"]}

    @bff_limits(result_max_bytes="200MiB", call_timeout_seconds=120)
    def export(self):
        return {"rows": []}

    @bff_stream()
    async def rows(self):
        yield {"id": 1}
        yield {"id": 2}
```

Import `Reports` normally from browser application code. During packaging,
Pytincture removes the implementation and emits a proxy with matching public
methods. Private names and undecorated classes are never registered.
A declared `call_timeout_seconds` is built into the method's generated client,
so the browser waits long enough. Rebuild prebuilt compiled and MicroPython
bundles after changing a declaration, and once after upgrading from 1.0.4 or
earlier; until then the browser stops waiting at the deployment timeout (see
[Browser waits](configuration.md#browser-waits)).

Methods default to POST. Declaring GET is an explicit contract that the method
is parameterless, read-only, safe to repeat, and bodyless.
Cookie-authenticated state-changing calls include the CSRF token automatically.
State-changing calls accept named JSON arguments, such as `{"page": 1}`, or
the legacy `{ "args": [], "kwargs": {} }` envelope used by existing proxies.
Swagger shows named arguments. See the [request contract](contracts/bff-v1.md)
for variadic arguments and envelope disambiguation. Pytincture rejects
duplicate keys, non-finite values, excessive nesting/items, and static
signature/type mismatches before importing or constructing application code.
Pytincture also validates exact Origin and
Fetch Metadata on browser requests, including read-only GETs and BFFs intentionally exposed
without authentication. API clients such as server-to-server jobs may omit
both browser headers; if either is supplied it must describe a same-origin
browser request.
The server checks the static operation manifest before importing a requested
module or constructing its class.

BFF work is admitted through a bounded per-worker queue. The configured call
deadline starts before module loading, construction, and policy enforcement;
timed-out synchronous work retains its slot until its worker thread actually
finishes. Streaming responses—including a `StreamingResponse` returned by app
code—are wrapped with item, byte, idle, and wall-time limits. Tune the
`BFF_*` settings for the worker count and expected page-sized payloads.
A method that takes large uploads can declare
`@bff_limits(request_max_bytes="12MiB")`, with a matching
`BFF_LIMIT_CEILINGS` entry. Its callers are then checked before the body is
read; see [uploads](configuration.md#uploads).
In `isolated-process` mode each call's child also has a CPU-time limit. A
CPU-bound method with a long timeout declares a matching
`@bff_limits(isolated_cpu_seconds=...)`; see
[per-method BFF limits](configuration.md#per-method-bff-limits).

Discovery records the canonical regular source file and its SHA-256 digest.
Execution reopens that file without following symlinks and requires the digest
to match, so a traversal, symlink, or discovery-to-import replacement is
rejected before browser or backend code executes.

## Authorization

`@bff_policy` records literal metadata. Policy-bearing exports fail startup
unless a server-side hook is configured before application modules are loaded:

```python
def enforce(user, policy, **context):
    if policy.get("role") not in set(user.get("roles", [])):
        return False
    return True

config = PytinctureConfig(
    modules_path="./apps",
    environment={"BFF_POLICY_HOOK_PATH": "security.enforce"},
)
```

The dotted callable is recommended for reproducible service startup. The
compatibility `set_bff_policy_hook()` API is public through 1.x.
Sync and async hooks may declare only the context parameters they use. Pytincture
passes accepted keyword parameters from `user`, `policy`, `application`,
`class_name`, `function_name`, `module_path`, and `request`. Existing hooks with
the six original parameters (without `application`) continue to work; hooks with
`**kwargs` receive all available context. Exceptions from the hook are propagated
without retrying it with another signature.
Pytincture enforces standard application, provider, issuer, tenant, role, and
operation predicates before the hook runs; the hook owns application-specific
metadata such as scopes or account entitlements.

The hook contract is fail-closed: return `True` to allow, `False` to deny with
403, or `None` for compatibility with hooks that allow by completing normally.
Raising `HTTPException` preserves its explicit denial status. Other exceptions
are sanitized as server failures, and any other return type is rejected rather
than treated as permission.

Generated clients raise a `PytinctureBFFError` before decoding any non-2xx
response. The error exposes only `status_code`, `operation`, and
`correlation_id`; the backend response body is intentionally not included.

For every synchronous exported method whose class does not already use that
name, the browser proxy also exposes an awaitable `<method>_async(...)`
companion. Existing synchronous calls remain
available through 1.x, but emit a `DeprecationWarning` and retain the browser
platform's unavoidable synchronous-XHR limitations. New browser code should
use the async companion; backend classes and the class-level decorator do not
need to change. Async fetches, response reads, and stream reads have a bounded
35-second browser wait in addition to the server-side limits.

Optional stateless replay tokens remain browser-held and work across workers
without Redis or sticky routing. Concurrent token demand shares one refill.
Low-watermark prefetch is best-effort: if it fails after a BFF mutation has
already succeeded, the successful result is returned and a generic browser
diagnostic is emitted; the next call retries the refill before sending another
mutation.

Sessions and generated BFF routes are scoped to the application used during
login. Exact module-relative paths are checked against the files packaged for
that application, so a same-named module elsewhere cannot inherit a grant.

## Saving a binary response to a file

Portable browser applications can save a BFF method's binary response straight
to a file the user picks. The bytes go from the network to the file in chunks:
they are not decoded, not held in memory, and not passed through Python.

```python
import asyncio, json
import js
from pyodide.ffi import create_proxy

def on_export_click(event):
    progress = create_proxy(lambda received, total: show_progress(received, total))
    operation = js.pytinctureBrowserBffDownload(
        "api/exports", "Exports", "download", json.dumps({"export_id": 7}),
        json.dumps({"filename": "export.xlsx", "contentType": "application/octet-stream"}),
        progress)

    async def finish():
        try:
            result = await operation.result
            report(result.status, result.code, result.appCode)
        finally:
            progress.destroy()  # release the callback once the result is in

    asyncio.ensure_future(finish())
```

- **Call it directly from the click handler.** The save dialog opens inside the
  call, before anything is sent. A browser refuses the dialog once the click is
  no longer current.
- **Options:** `filename` (the name offered in the dialog; the server's
  `Content-Disposition` name is ignored), `contentType` (the media type the
  response must have), and optionally `method`, `timeoutSeconds` (the wait for
  the response to start) and `idleTimeoutSeconds` (default 60, the longest gap
  in the data).
- **The call returns `{result, cancel}` at once.** `cancel()` stops the request
  and discards the partial file; it returns `false` once the file is being
  committed. `result` never rejects.
- **`result`** is `{status, code, appCode, httpStatus, bytes, cleanedUp}`.
  `status` is `completed`, `cancelled` or `failed`. It is `completed` only when
  the number of bytes received equals the response's `Content-Length` and the
  file was committed. `cleanedUp` is `false` if the partial file could not be
  discarded.

| `code` | Meaning |
|---|---|
| `unsupported` | No save dialog in this browser, or not a secure context. Nothing was requested. |
| `invalid-request` | Bad filename, media type, target or option. Nothing was requested. |
| `sign-in-required`, `permission-denied`, `not-found`, `expired` | Status 401, 403, 404, 410. |
| `server-error` | Any other status that is not 200. |
| `app-error` | The method answered with JSON instead of the file. `appCode` holds its `error_code` (or `code`) if that is a short token; nothing else from the body is returned. |
| `invalid-response` | Wrong media type, a `Content-Encoding`, or no valid `Content-Length`. |
| `size-mismatch`, `interrupted` | The body was longer or shorter than declared, broke off, or stalled. |
| `save-failed` | The file could not be opened, written or committed. |

**Browsers.** This needs `showSaveFilePicker`, which today means desktop
Chromium browsers over HTTPS or on localhost. Elsewhere the result is
`unsupported`; there is no in-memory fallback. After a failed or cancelled
download, a file the dialog created can remain, empty. That includes a file
the user chose to replace: its old contents are not restored, so warn before
offering to save over something the user still needs.

**On the server**, the response must carry a `Content-Length`: without one a
cut-off file cannot be told from a whole one, and the download is refused. A
method can send the file in three ways:

- **Return a `StreamingResponse` with a `Content-Length` header.** The stream
  limits apply, and the call holds a BFF slot until the body ends. Raise
  `stream_max_bytes` and `stream_max_seconds` with `@bff_limits` for files over
  50 MiB or 300 seconds. A declared length above `stream_max_bytes` is refused
  with 413 before any body; the response's background task still runs, so
  cleanup placed there is not skipped. If the source or a limit ends the body
  early, or the source sends more than it declared, the connection breaks, so
  the browser never sees a wrong-sized file as complete.
- **Return a `Response` subclass with an empty body whose `__call__` sends
  another response.** It runs as it is: BFF limits, timeouts and slots do not
  cover its body, so the method must bound it itself.
- **Return `Response(content=bytes)`** for small files, within
  `BFF_RESULT_MAX_BYTES`. The whole file is held in memory.

To report an application error, answer with JSON such as
`{"error_code": "export_expired"}`. A JSON export must be sent with
`Content-Disposition: attachment` so it isn't taken for an error.

Do not let a proxy compress these responses: a `Content-Encoding` is refused.
A returned `StreamingResponse` or `FileResponse` is not supported in
`isolated-process` or `sandboxed-process` mode, and live microapps have no
download call yet.

## Limits and streaming

The bounded request body must arrive within
`BFF_REQUEST_INGRESS_TIMEOUT_SECONDS` before it consumes a BFF execution slot.
This upload-only limit is independent of backend runtime. Non-streaming calls
are then bounded by `BFF_CALL_TIMEOUT_SECONDS`. Streams are
bounded by `BFF_STREAM_MAX_SECONDS` and `BFF_STREAM_MAX_BYTES`; Pytincture
closes sync/async iterators on completion, timeout, byte limit, or disconnect.
Each produced frame has its own `BFF_STREAM_WRITE_TIMEOUT_SECONDS` write
deadline. The deadline resets while chunks keep moving, so it does not limit
the total duration of a healthy stream.
Finite generators returned by non-streaming methods become JSON arrays and are
also bounded by the ordinary result item/depth/byte limits. Return an async
iterable only from a method declared with `@bff_stream()`.
The default stream framing is newline-delimited JSON. Use `@bff_stream(raw=True,
media_type=...)` only when the method yields correctly encoded bytes/text.

### Streams in isolated and sandboxed modes

With `BFF_EXECUTION_MODE=isolated-process` or `sandboxed-process`, a
`@bff_stream` method runs in its own child process for the whole stream and
holds that child's admission slot until the stream ends. The child serializes
each item exactly as trusted mode would, so response bodies and headers are the
same in every mode. The worker forwards the bytes and applies the usual stream
limits and timeouts; the child also stops at the item and byte limits.

- **Limits** end the stream normally, as in trusted mode: the client gets every
  item sent so far and `bff.stream.finish` logs the reason.
- **A crash** (an exception in the generator, or the child dying) cuts the
  response off, like a trusted generator that raises. Nothing about the error
  leaves the child; the finish log says `reason=failed`.
- **Ending early** (a disconnect, a timeout or a limit) stops the child: SIGTERM,
  then SIGKILL after 0.5 s.
- **CPU time:** `BFF_ISOLATED_CPU_SECONDS` covers the whole stream, not each
  item. Raise it for methods that compute for a long time while streaming. A
  sandboxed child also has a hard deadline of the call timeout plus
  `BFF_STREAM_MAX_SECONDS` plus 5 s, in case its worker dies.
- A method that returns a `StreamingResponse` object fails in these modes. Yield
  the items instead.

The normative transport, error, authentication, and compatibility rules are
in the [BFF v1 contract](contracts/bff-v1.md).

On AWS Lambda, use the [Web Adapter + Uvicorn deployment recipe](aws-lambda.md)
to preserve incremental `@bff_stream` delivery. A buffered adapter such as
ordinary Mangum cannot deliver those chunks incrementally.
