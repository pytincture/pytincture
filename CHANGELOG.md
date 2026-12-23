# Changelog

This project follows semantic versioning from 1.0. Dates and final entries are
set when a release is published.

## 1.2.1 — 2026-12-23

Upgrading: no behaviour changes for existing apps, and portable browser
bundles don't need a rebuild. Prebuilt appcode archives do, as with every
release: one made by `pytincture-build-appcode` is bound to the exact
framework version, so a 1.2.1 server refuses a 1.2.0 archive. To serve a
portable bundle with more than 256 source files, upgrade the server as well
as the build; see the entry below for browsers that visited before.

- Portable browser bundles may hold 1024 Python source files, up from 256
  (#464). The count covers the whole bundle, so the widget wheel alone used
  78 to 116 of the 256 and a mid-sized application reached the limit. The
  8 MiB limit on total source is unchanged. The build error now names the
  limit that was hit and the bundle's actual count. A bundle with more than
  256 files needs the server upgraded too: the loader it sends enforces the
  same limit, and an older one refuses the bundle with "Invalid Python
  source bundle". A browser that cached the older loader keeps refusing it
  after the upgrade, until its cache is cleared: the framework's JavaScript
  is served as immutable at an unversioned path. Browser wheels for live microapps keep their
  256 file limit.

## 1.2.0 — 2026-12-22

Upgrading: nothing is required. Two behaviours change for existing apps.
- A BFF method that returns a `StreamingResponse` with a `Content-Length`
  must declare the right length. A wrong one now breaks the connection, and
  one above the method's `stream_max_bytes` gets a 413.
- Portable browser applications leave for the login page when a BFF call gets
  a 401. A method or hook that raises 401 for another reason should use 403.

Rebuild portable bundles to get the binary download and the login redirect.

- Portable browser applications now go to `/{application}/login` when a BFF
  call gets a 401, as applications with generated clients already do.
  Before, the call only raised `BFF <Class>.<method> failed (401)` and the
  page stayed up with an expired session. The error is still raised, now with
  `sign_in_required` set, so code that already handles a 401 keeps working.
  Rebuild portable bundles to get it. Live microapps and
  `pytinctureBrowserBffDownload` are unchanged.
- Portable browser applications can save a BFF method's binary response to a
  file the user picks, with `pytinctureBrowserBffDownload` (#452). Bytes are
  streamed to the file and never held in memory; a short, interrupted or
  refused transfer is never reported as saved. It needs `showSaveFilePicker`
  (desktop Chromium browsers in a secure context) and reports `unsupported`
  elsewhere. Rebuild portable bundles to get it. See
  [the BFF guide](docs/bff-guide.md#saving-a-binary-response-to-a-file).
- A `StreamingResponse` returned by a BFF method keeps a valid declared
  `Content-Length` (#455). Before, the header was dropped. A declared length
  above the method's `stream_max_bytes` now gets a 413, and a body that ends
  short of its declared length, or runs past it, breaks the connection. A
  method that declares a wrong length used to work and now fails.

## 1.1.0 — 2026-12-09

Upgrading: the breaking change below is in live microapps, which are
experimental. Everything else is opt-in or keeps today's behaviour.
- Live microapp hosts now sandbox BFF calls by default, which needs Linux with
  Landlock. On a kernel without it, `start()` fails and names
  `LiveMicroappManager(..., sandbox=False)`.
- A variable a live microapp's BFF code reads must be approved as a setting
  with its release. Drop `session_secret` from `LiveMicroappManager`.
- A base app wrapped in middleware passes `pytincture_app=` to
  `create_microapp_host`.
- Rebuild prebuilt compiled and MicroPython bundles once (see the
  `@bff_limits` entry below).


- **Breaking:** live microapp workers no longer get the platform's secrets or
  its environment. The host verifies each BFF caller and forwards only the
  verified identity (#443):
  - It checks the session (expiry, revocation, CSRF and browser checks) or a BFF
    bearer token, and slides the session cookie.
  - Workers get no cookies or tokens, and no session key, provider secrets or
    `environment` passthrough. They get the non-secret configuration and a
    random key of their own.
  - A variable an app's BFF code reads now needs approving with the release, in
    `install(..., settings=)` or the environment record's `settings`.
  - `create_microapp_host(..., identify=)` lets a platform with its own login
    supply the verified user.
  - A base app wrapped in ASGI middleware passes the PyTincture app as
    `create_microapp_host(..., pytincture_app=)`, so the host can verify its
    sessions. Without it, wrapped apps' callers reach workers as anonymous.
  - `LiveMicroappManager` no longer needs a shared `session_secret`.
  - One-time BFF request proofs don't apply on live microapp routes, which never
    received them; signed-in live calls were refused with 409 when they were on.
- Add deployment recipes for hybrid post-quantum TLS behind a proxy.
  `deploy/pq-tls-alb` maps each ALB security policy to its `-PQ-` counterpart
  for `prefer`. `deploy/pq-tls-nginx` has an Nginx image (OpenSSL 3.5+), an
  NLB + ECS CloudFormation template for `require` or `prefer`, with the HTTP
  redirect and HSTS the production edge audit expects, and a local Podman
  handshake check (#433).
- Live microapps now run their BFF calls sandboxed by default.
  `LiveMicroappManager(..., sandbox=False)` opts out, and `start()` names it on a
  kernel without Landlock. A microapp declares the access it needs in its
  manifest (`build_app_manifest(..., sandbox=...)`, `--sandbox FILE`). The
  manager refuses a grant beyond that declaration at install and at start, and
  `read_sandbox_request()` shows reviewers the request before approval (#430).
- Run `@bff_stream` methods in `isolated-process` and `sandboxed-process`
  modes instead of refusing them with 501. Each stream has its own child for
  its whole length; bodies match trusted mode, and a disconnect, timeout or
  limit stops the child. Generated microapp proxies and `context.streamBff`
  can read streams, and the microapp host now notices a browser leaving while
  a stream waits between items (#430).
- Experimental sandboxed BFF children can no longer start processes, only
  threads. Each call gets its own scratch folder, deleted afterwards, and
  limited by `BFF_SANDBOX_SCRATCH_MAX_BYTES` and `BFF_SANDBOX_SCRATCH_MAX_FILES`
  (#430).
- Release code in a sandboxed live microapp is importable only inside the
  confined fork server and its children (`BFF_SANDBOX_IMPORT_PATHS`), never in
  the worker. Before, a release shipping a module named like a host module
  could run it unconfined. Live microapp installs now refuse wheels whose
  top-level modules are standard-library names or `pytincture` (#430).
- Support Python 3.15 alongside 3.13 and 3.14, and run the unit tests on it
  in CI. The browser runtime stays on Pyodide's Python 3.13 (#431).
- Add `PYTINCTURE_TLS_HYBRID=prefer|require` for hybrid post-quantum TLS
  (`X25519MLKEM768`) when PyTincture serves HTTPS itself. Unset changes
  nothing. `require` needs Python 3.15. Apps that run Uvicorn themselves get the
  same with `pytincture.tls.uvicorn_tls_options()` (#432).
- Send an expired browser session to the application login page when the page
  URL has a query or fragment, and when a replay-proof refill is what finds the
  session expired (#425).
- Keep replay-proof refills working for the whole authenticated session. The
  browser capsule expired after the idle lifetime even while the session was
  still being extended by activity (#425).
- Add `@bff_limits` to override BFF result, request-shape, call-timeout and
  stream limits per class or method. Methods can lower or raise limits;
  `BFF_LIMIT_CEILINGS` optionally caps how far a declaration may raise one.
  Live microapps can only lower limits
  (#428).
- `@bff_limits` can set a method's upload byte limit (`request_max_bytes`) and
  upload timeout (`request_ingress_timeout_seconds`). A method that raises
  either one has its callers signed in, authorized and checked by policy before
  the body is read, so failed callers never send the larger body. Raising
  either one needs an entry for it in `BFF_LIMIT_CEILINGS`, and
  `MAX_REQUEST_BODY_BYTES` stays the hard cap: a declaration above it fails at
  startup. A policy hook can't read such a method's body. The live microapp
  manager now names each declared limit above the host's, instead of reporting
  that the worker exited (#428).
- `@bff_limits(isolated_cpu_seconds=...)` sets the CPU-time limit of a method's
  `isolated-process` child, like the other limits. A call that runs out of
  CPU now returns 504 naming `BFF_ISOLATED_CPU_SECONDS`, instead of a generic
  500 (#436).
- Let generated Pyodide, compiled and MicroPython clients wait longer than 35
  seconds when the server timeout is longer. Pages supply the deployment's
  timeouts at load, so prebuilt clients follow a change to them without a
  rebuild. A method's declared `call_timeout_seconds` is built into its
  client, so changing one needs a rebuild. **Upgrading:** if any method
  declares a timeout, rebuild compiled and MicroPython bundles made by 1.0.4
  or earlier once; until then the browser gives up at the deployment timeout
  while the server keeps working (#437).

## 1.0.4 — 2026-11-17

- Add a trusted microapp browser-wheel build step using the existing static BFF
  proxy generator. Keep BFF code, imports and defaults private while binding
  generated calls to each microapp release for aggregate and live delivery.
- Exclude BFF package initializers and dependencies reached only through them
  from generated browser wheels.
- Reject BFF implementations and private/opaque code files in microapp browser
  wheels and base UI wheels before publication. Recheck restored artifacts and
  require prebuilt aggregate contents to match the approved browser wheel lock.
  Preserve versioned backend calls through the existing microapp context API.

## 1.0.3 — 2026-11-11

- Add a separate environment bundle build command so S3 artifacts can be ready
  before web backends start. Add an optional backend mode that only consumes
  published bundles, with BFF readiness still checked on each replica.
- Add opt-in environment manifests and S3/local object stores. Reuse matching
  bundles at startup or reconcile installed wheel versions before readiness.
- Coordinate ECS builders with conditional writes and renewable fenced leases;
  publish immutable aggregate browser archives with an atomic active pointer.
- Persist approved live install requests before acknowledgment, build in the
  background, and automatically detect bundled apps in browser startup.
- Refresh open clients on BFF revision headers and load missing browser wheels
  into the existing interpreter. Preserve loaded app versions until safe reload.
- Add optional direct S3 browser delivery, environment status and install routes,
  replica BFF restoration, authorization checks, and an ECS/S3 setup guide.
- Preserve existing FastAPI, folder-based, Lambda and manual live-host defaults.

## 1.0.2 — 2026-11-05

- Add the explicit `microapps` server extra and an opt-in live microapp host: staged approved pure-Python wheels, separate
  versioned BFF workers, persistent catalog, environment authorization and rollback.
- Add browser discovery and verified live loading into the existing Pyodide
  interpreter, with mount/unmount hooks and explicit runtime/module-conflict errors.
- Exercise live installation in real Chromium/Pyodide without a page reload or
  another WASM download. Image rebuilding and CloudFront are not required.
- Add experimental, opt-in app-wheel inventories and installed-package loading
  through the existing FastAPI factory, with version and integrity checks.
- Document package publication, human approval, environment selection, and ECS/S3
  delivery. CloudFront is optional; existing app-folder loading remains unchanged.
- Include the grouped dependency refresh merged in #415 and HTTP-client-compatible
  OAuth/session test fixtures.
- Preserve classic-script startup with opt-in asynchronous live-loader creation;
  update release artifact inventories and patch both dependency lockfiles.

## 1.0.1 — 2026-10-26

- Consolidate dependency updates into one tested maintenance release: FastMCP
  and fastmcp-slim 4.1.2, filelock 4.2.1, certifi 2026.10.19,
  opentelemetry-api 1.45.1, and setuptools 84.2.1.
- Update Playwright to 1.64.1 and Swagger UI to 5.34.0; regenerate the bundled
  Swagger assets and their integrity metadata.
- Update pinned setup-python, setup-uv and PyPI publishing actions.
- Raise vulnerable dependency minimums for python-multipart, Authlib and pytest,
  and exclude affected FastMCP releases while retaining the patched 3.x line.
- Refresh the separate hash-locked Book Library conformance environment to the
  same patched dependency versions.
- Group scheduled Python, npm and GitHub Actions version updates into one weekly
  Dependabot PR so the combined dependency graph is reviewed and tested together.
- Preserve public APIs, configuration defaults, normal FastAPI/ASGI deployment,
  and the opt-in Lambda startup path.

## 1.0.0 — 2026-10-17

- Add a Lambda staging command that generates BFF metadata and precompiles
  dependencies with checked-hash bytecode, preserving source checks and normal
  assertions/docstrings. Defer desktop launcher imports and select HTTP-only
  Uvicorn transports in the Lambda launcher. Add optional provisioned concurrency
  through a published version/alias; defaults remain unprovisioned.
- Add optional deployment-built server BFF manifests to move initial source
  parsing out of startup. Browser/appcode builders can emit a separate private
  artifact; source digests, policy checks and execution verification remain active.
- Load MCP, OAuth and SAML dependencies only when their features are enabled, reducing
  cold-start work when optional extras are installed but unused.
- Reuse unchanged BFF manifests for startup policy validation and MCP tool
  registration. Recheck source bytes and discover added/deleted files before
  reuse; retain forced reparsing for explicit registry reloads.

## 1.0.0rc15 — 2026-10-13

- Backport the CVE-2026-82049 tarfile link fix into the bundled Pyodide
  standard library, including the browser filesystem fallback. Preserve safe
  archive extraction and record the reproducible patch and artifact hashes (#391).
- Remove the chat, voice and wapyt application test stack, including LiteLLM.
  Retain Book Library conformance across all three runtime modes, update its
  PyJWT and python-dotenv locks, and audit that environment in CI (#397).
- Update Playwright to 1.64.0 and the pinned setup-node, setup-uv,
  download-artifact and upload-artifact actions (#392–#396).

## 1.0.0rc14 — 2026-10-12

- Reduce BFF result processing and source-analysis overhead (#385). Plain JSON
  results use a bounded private snapshot and a conservatively pre-sized fast
  encoder; complex values and uncertain sizes retain compatibility conversion
  and incremental byte checks. Cache only bounded compilation/source-analysis
  work, preserving fresh modules, per-request authorization, source verification,
  serialization limits, and streaming behavior.
- Add `BFF_CACHE_REVALIDATION` (default `true`) for explicit immutable-code
  benchmarking. Setting it to `false` skips warm registry/graph freshness checks;
  cold discovery, execution-source verification, authorization, and response
  limits still run. Restart workers after application-code changes in this mode.
- Add a Lambda Web Adapter deployment recipe and private CloudFormation
  template that preserve existing `@bff_stream` APIs under Uvicorn. Include a
  bounded Nova Micro chat example, a reusable local streaming forwarder and
  automated transport checks. Document the live AWS evidence and remaining
  production qualification boundaries; no AWS SDK dependency is added to the
  framework package.
- Add opt-in `PYTINCTURE_BROWSER_FRAME_ORIGINS` and
  `PYTINCTURE_BROWSER_ALLOW_BLOB_FRAMES` controls for iframe sources. Keep the
  existing CSP by default and preserve frame-ancestor and object/embed guards.

- Move the maintained service and standalone quickstarts to MIT-licensed
  `wapyt==0.2.0` with an explicit service widget allowlist (#384).

## 1.0.0rc13 — 2026-10-07

- Add opt-in Microsoft sign-in across organizations using a platform-owned
  registration. Keep explicit-tenant login as the default, validate tenant
  and signing-key issuers, and preserve application admission rules (#382).
- Update Swagger UI and its locked asset integrity, the CodeMirror browser
  acceptance fixture, the conformance multidict dependency, and setup-uv
  (#373, #360, #380, #366).
- Support contained application-file opens on Windows, editable widget package
  discovery, and loopback development email login without the password extra
  (#377, #379, #378).
- Add `cookie_namespace` / `AUTH_COOKIE_NAMESPACE` (default `pytincture`) so
  services sharing a host can use distinct session, CSRF, and SAML handshake
  cookie names (#375). Browsers scope cookies by host, not port, so two
  services on one host previously signed each other out. HTTPS names keep the
  `__Host-` prefix; the browser runtime and generated BFF clients accept
  `__Host-<namespace>-csrf` and `<namespace>-dev-csrf` instead of the two fixed
  names. Default cookie names are unchanged.

## 1.0.0rc12 — 2026-10-05

- Fix the five-second service-worker startup delay (#372): redirect application
  pages to their scoped trailing-slash URLs while preserving existing entry
  links. Keep BFF, appcode, auth, and frontend endpoints unchanged; use absolute
  loader URLs, report service-worker timing, and clean up timed-out listeners.
  Add `enable_service_worker` / `PYTINCTURE_ENABLE_SERVICE_WORKER` (default true).

- Fix BFF admission cleanup when a stream disconnects before response headers.
- Preserve Pydantic JSON serializers and field aliases while bounding lazy model
  inputs before serialization.
- Encode default streamed strings as JSON values, preserving their types and
  embedded newlines. For hand-encoded text/SSE frames, use `bff_stream(raw=True)`;
  existing pre-encoded byte frames keep their newline framing.
- Support relative imports in nested BFF modules with package contexts isolated
  by application source root.
- Preserve PUT/PATCH/DELETE in portable BFF clients and avoid overwriting declared
  methods with generated async companions.
- Keep legacy BFF transport helpers separate from exported `fetch`, `fetch_sync`,
  and `fetch_stream` members, and generate GET properties for annotated attributes.

## 1.0.0rc11 — 2026-09-30

- Refresh the hash-locked PyJWT dependency to 2.15.1 and urllib3 to 2.8.0
  to resolve release dependency audit findings.

- Report BFF request/result byte, item and depth limits with the exact setting,
  effective threshold, observed lower bound and processing stage. Preserve
  numeric diagnostics across isolated workers and partial async collections.
- Expose safe limit metadata in JSON, structured logs and bounded response
  headers; generated Python and portable browser clients include the setting
  in exceptions without reading arbitrary error response bodies.
- Distinguish BFF queue saturation, admission timeout, upload timeout and
  execution timeout. Report stream limits in server logs after headers start,
  including nested-item failures previously mislabeled as byte failures.
- Raise ordinary result and stream defaults to 50 MiB and 1,000,000 items;
  BFF requests to 8 MiB and 100,000 items; and the global request cap to 16 MiB.
  Explicit overrides remain authoritative. Depth, execution time, concurrency,
  password/login and session limits retain their previous defaults.

## 1.0.0rc10 — 2026-09-21

- Add explicit `server-only-imports` to portable builds: skip server dependency
  discovery and packaging, preserve guarded imports and browser fallbacks in
  both engines, reject unguarded imports with source locations, and keep normal
  BFF stub generation and real client inputs.

## 1.0.0rc9 — 2026-09-21

- Lower nested f-strings into MicroPython-compatible formatting expressions,
  preserving lazy branches, conversion/formatting order, custom formatters and
  await without application changes; retain native Pyodide behavior.

- Guard conventional Widgetset font initializers before resource reading/encoding
  when portable package assets are ready, with per-function build diagnostics.
- Reference verified assets from package-resource manifests instead of shipping a
  duplicate Base64 payload; preserve file reads and older bundle loading.
- Support named `pyodide.code.run_js` imports in MicroPython and route Widgetset
  calls through asset ownership checks without changing application CSP.

- Add profile-2 MicroPython string, UUID, Base64, HTML parser/entity, context-manager,
  CSV, ZIP-reader, and managed event-listener support with recursive shim discovery.
  UUID4 now returns UUID values consistently; existing profile-1 bundles remain loadable.
- Pin portable Path suffix tests to the browser's CPython 3.13 semantics so Python
  3.14 build hosts do not produce false parity failures.
- Add portable `create_once_callable`, preserve valid catch-all exception handlers,
  and provide documented MicroPython `pathlib.Path` and `html.escape` subsets.
- Install verified resources into both portable filesystems so Path-based resource
  reads work in MicroPython as well as Pyodide.
- Support allowlisted computed `importlib.import_module` calls with runtime
  exact-name checks, and MicroPython `time.monotonic()` using the browser clock.
- Preserve exact BFF policy-hook signatures by passing only accepted context
  keywords; hooks with `**kwargs` continue receiving the complete context.
- Restore portable registry substitutions through explicit import aliases,
  MicroPython environment defaults and ordered collection unpacking.
- Restore legacy browser discovery of indirect MainWindow subclasses and aliases,
  and include discovered installed pure-Python client dependencies in appcode.
- Add a widget-scoped bridge so conventional existing Widgetset loaders adopt
  already-loaded portable assets without requiring immediate Widgetset changes.
- Add private-application pattern fixtures across both portable engines and legacy
  Pyodide. These fixtures do not claim validation of unavailable client source.

## 1.0.0rc8 — 2026-09-20

- Separate browser engine from explicit legacy-package/portable-bundle delivery;
  manifests never change the default legacy Pyodide path. Runtime query overrides
  require a development/testing opt-in.
- Add native portable Pyodide sources, per-engine compatibility reports, immutable
  resource bundles, integrity verification, package data and CSS dependency checks.
- Publish runtime identity and granular startup timings, and an asset ownership
  hook so portable widgetsets can adopt already-loaded JavaScript and CSS.
- Add independent exact HTTPS script/style/font origin configuration, keeping CSP
  defaults intact, plus editor/modal and real-application conformance checks.

- Add opt-in MicroPython WebAssembly for compatible applications with an
  explicit browser build. Pyodide remains the default; existing applications
  retain their package-loading path without configuration or source changes.
- Add environment-backed opt-ins for same-origin camera, microphone,
  geolocation, and Payment Request API use. Permissions-Policy continues to
  block all four by default; browser permission requirements still apply.
- Update FastMCP support to include 4.x, setuptools to 84.0.0, Swagger UI to
  5.32.15, Playwright to 1.63.0, and setup-uv to 10.1.0.

## 1.0.0rc7 — 2026-09-18

- Add application-branded, module-level BFF Swagger pages with extensionless
  nested module URLs, real function argument and response schemas, inline
  sign-in, and optional production documentation controls.
- Accept named JSON arguments alongside the existing generated-client
  envelope, using the same validation and authorization boundaries.
- Add `@bff_external` and `include_session_methods_in_docs`; documentation
  includes session methods by default in explicit development mode only.
- Add short-lived user and application bearer tokens. Operator-managed API
  clients receive grants for exact classes or methods, with hashed secrets,
  rotation, immediate revocation on subsequent calls, and audit records.
  Application credentials require HTTPS outside loopback development and a
  shared local SQLite registry for workers on one host.
- Remove late Pyodide preload hints that caused unused-preload browser warnings.

## 1.0.0rc6 — 2026-09-03

- Complete the self-hosted Material Design Icons asset chain by shipping the
  stylesheet source map with its CSS and font, including it in the framework
  integrity manifest, release inventories, service-worker manifest, and
  browser acceptance coverage. This removes the missing-map request without
  restoring a third-party CDN dependency.

## 1.0.0rc5 — 2026-09-03

- Publish Python releases through the protected PyPI environment with the
  project-scoped API token, after exact tag, ancestry, release-run, hash, and
  GitHub-attestation verification. The token is unavailable to build and test
  jobs.
- Release optional isolated-process admission and close partial IPC/process
  resources after pipe creation, process construction, or child-start failure.
  Double its defaults to eight children per worker and four per stable identity;
  trusted thread/async execution is unchanged and operators can retain `4`/`2`.
- Let concurrent replay-token callers safely span any number of server batches:
  waiters share one shielded refill, recheck the pool, and refill again only
  when needed. One cancelled or failed waiter no longer disrupts later callers,
  and replay tokens remain optional and stateless by default.
- Validate warm appcode cache entries from a bounded fingerprint of only the
  relevant source files and discovery directories, with the existing graph
  file/directory scan limits and a configurable two-second deadline. Relevant
  development changes still rebuild automatically; production prebuilds avoid
  runtime archive discovery entirely.
- Canonicalize service-worker cache entries to the approved asset pathname and
  instance UUID, dropping unrelated query parameters. Activation prunes
  polluted entries and stale caches only for the same Pytincture application;
  address-bar behavior and required `?uuid` cache busting are unchanged.
- Abort asynchronous browser BFF fetches when their Python task times out or
  is cancelled, and cancel streaming readers on normal completion, timeout,
  cancellation, or explicit iterator close. Existing synchronous, async,
  streaming, and `yield` APIs are unchanged.
- Select one exact CSRF cookie mode in the hosted runtime and use it for both
  browser logging and generated BFF clients. Production no longer considers a
  development-cookie alias, while local HTTP development and portable prebuilt
  appcode remain supported.
- Bound anonymous SAML login and metadata setup with configurable per-peer
  limits, dedicated toolkit concurrency/queue/runtime admission, and off-loop
  execution after application validation. Cache metadata in a bounded
  per-worker LRU keyed by the effective settings digest; SAML remains stateless.
- Keep default signed-cookie authentication fully stateless and local while
  routing every explicitly enabled shared session-revocation read through
  bounded asynchronous admission, off-loop execution, a short deadline, and
  the existing provider circuit breaker. Redis remains optional.
- Bound appcode responses for their full download lifetime with configurable
  per-peer/per-worker admission and write/total deadlines. Add optional atomic
  production prebuilds through `pytincture-build-appcode`, with exact archive,
  source-manifest, and transformer-version verification; dynamic development
  packaging stays the default and backend source remains required.
- Bound BFF request-body buffering with separate configurable per-peer and
  per-worker upload admission before the first receive. Queued calls do not
  buffer bodies, upload slots are released before execution admission, and
  existing sync, async, long-running, and streaming behavior is unchanged.
- Bound password-form, password-JSON, and SAML ACS uploads with configurable
  per-peer/per-worker admission plus independent idle and total deadlines.
  Disabled features, unsupported content types, missing applications, and
  unknown SAML providers are rejected before body parsing. These limits cover
  upload only and add no session store or Redis requirement.
- Prevent application cache headers from making authenticated/session-bearing
  or BFF responses public. Protected responses are always private/no-store,
  intentionally public responses cannot carry cookies, and immutable public
  framework assets retain their existing cache behavior.
- Add opt-in minimal and operator-only health/readiness detail modes while
  preserving public probe status, existing detailed development responses,
  and the existing public/authenticated/disabled API-documentation controls.
  Operator details use a strong stateless Bearer token; no Redis or sticky
  routing is required.

## 1.0.0rc4 — 2026-09-01

- Pin the browser compatibility runtime to `dhxpyt==0.9.18`, which renders
  assistant and ordinary widget data as inert content, isolates artifact
  previews, authenticates preview messages, and bounds chat persistence.
  Existing applications that explicitly configure a chat `storageKey` retain
  persistence; implicit plaintext history persistence is removed.
- Replace pickle across the optional isolated-process BFF boundary with a
  bounded canonical JSON protocol and reject encrypted SAML assertions before
  toolkit processing. Isolated-process calls must use JSON-compatible values,
  and IdPs must send signed, unencrypted assertions.
- Retain BFF admission until abandoned synchronous streams actually finish,
  bound browser fetch/body/stream waits, make replay-token refill single-flight,
  and preserve existing synchronous generated methods while adding async
  companions. These controls add no Redis, sticky routing, or server session.
- Bound, rate-limit, cache, and conditionally serve exact widget wheels; verify
  the complete built-in dhxpyt wheel before import while keeping PyPI first and
  backend real-version/development-version fallback behavior.
- Qualify the exact production proxy virtual host and overwritten client IP,
  reject special or ambiguous release-archive members, require explicit opt-in
  for unverified external Pyodide, and byte-compare independently built release
  artifacts from frozen dependency inputs.
- Record machine-readable dispositions and compatibility effects for all 12
  findings from the 2026-09-01 review. Class-level `@backend_for_frontend`,
  pluggable widgetsets, stateless signed browser sessions, and load-balanced
  Redis-free deployments remain supported.

## 1.0.0rc3 — 2026-09-01

- Discover installed widget metadata from static source/distribution records
  without importing browser packages on the server. Add an optional
  deployment-owned widget distribution/version/asset-hash trust policy that
  overrides wheel self-attestation and fails closed, and serialize all service
  widget/page metadata safely for HTML script context. Pluggable pinned
  widgetsets remain the default and the policy adds no runtime state or Redis.
- Freeze Python CI and release-build inputs through the hash-bearing `uv.lock`,
  enforce exact wheel/sdist/npm file inventories, generate a complete SPDX
  inventory for every embedded Pyodide catalog component, verify vendored core
  bytes against the official release archive, and add deterministic plus
  history-wide secret scanning. These are release controls only and add no
  runtime service, session state, or Redis requirement.
- Protect dynamic responses with private/no-store and cookie/authorization
  variance; make raw Uvicorn access logging opt-in and path-only; strictly
  bound, rate-limit, and schema-check browser diagnostics while disabling them
  for no-auth services unless explicitly enabled. API documentation can now be
  public, authenticated, or disabled, and final qualification requires durable
  production-edge HTTPS/HSTS/canonical-origin/proxy evidence. These controls
  add no session store and do not require Redis.
- Offload SAML XML/signature validation and optional shared-store work from
  async request paths under bounded admission and deadlines. Readiness checks
  are briefly coalesced, and the legacy Redis read cache is disabled by
  default; its opt-in mode is positive-only, TTL-bound, and size-bound. Redis
  remains optional and normal browser-carried sessions remain stateless.
- Stream direct public assets from verified no-follow descriptors in bounded
  chunks, perform file I/O off the event loop, and make HEAD metadata-only.
  Warm appcode archives now validate cached source digests through file and
  directory identity metadata before any source reread; the per-worker LRU is
  bounded by aggregate bytes as well as entry count.
- Bound ordinary BFF JSON responses by configurable serialized bytes, depth,
  and item count, and serialize stream items under the remaining byte budget
  before retaining them. Add an opt-in process executor with killable wall
  time, CPU/memory/output limits, and worker/per-user admission; trusted thread
  execution remains the default and process isolation is not mandatory.
- Bound the optional, default-off BFF replay-proof feature with per-session,
  per-peer, and per-worker refill quotas plus expiration-indexed worker/session
  storage caps. Add a vendor-neutral atomic-store contract and fail startup
  when strict fleet-wide single use is requested without a shared provider.
  Ordinary sessions and load balancing remain stateless and Redis-free.
- Make generated sync, async, and streaming BFF clients require a 2xx response
  before decoding. Non-2xx responses raise `PytinctureBFFError` with only the
  status, operation, and request correlation id; 401 still redirects to login.
  Policy hooks now treat `False` as denial and reject invalid return types.
- Canonicalize BFF calls to one `{args, kwargs}` JSON object encoded once;
  reject duplicate keys, non-finite values, excessive structure, malformed
  arguments, and static signature/type mismatches before application import or
  construction. GET exports are now a parameterless/read-only contract with
  browser Origin/Fetch Metadata enforcement. No server-side state is added.
- Require SAML request correlation to be authenticated by either the validated
  Response signature or an exact `InResponseTo` inside the validated assertion
  signature, reject SHA-1 and unknown XML signature/digest algorithms, and cap
  the browser session to the earliest assertion/session expiry. Assertion-only
  IdPs remain supported, and the handshake remains stateless and Redis-free.
- Make service icons and the standalone runtime fully self-hostable: vendor the
  Material Design stylesheet/font, publish a versioned runtime/Pyodide/WASM/
  standard-library integrity manifest, verify installed bytes during static
  asset export, and require SRI plus anonymous CORS for explicitly external
  Pyodide scripts or icon CSS. The icon feature and CDN convenience mode remain.
- Remove the direct local npm publication script. The protected
  `npm-publish.yml` retained-artifact/attestation/OIDC workflow is now the sole
  registry publication path; local build and `npm pack --dry-run` inspection
  remain credential-free.
- Add stateless, fail-closed per-application identity admission for shared
  multi-app services. Optional rules constrain provider, issuer, tenant,
  subject, email/domain, and role before session issuance and whenever the
  signed application audience is enforced. Empty configuration preserves the
  simple single-trust service model; Redis and sticky sessions are not needed.
- Remove the unscoped `/classcall/...` compatibility routes. Every BFF call,
  including no-auth and MCP-backed calls, now names a real application and
  passes exact application graph membership before dispatch. Generated stubs,
  OpenAPI metadata, and the public contract emit scoped routes only; the class
  decorator remains the no-auth export decision without a second allowlist.
- Bind static BFF operations to exact class and member source identities,
  reject duplicate definitions and post-export rebinding before module import,
  track assignment expressions inside comprehensions, require the Pytincture
  export decorator to be outermost, and verify the runtime wrapper/member
  before class construction. The class-level export API remains unchanged.
- Replace long-lived PyPI credentials and in-CI publication with a protected
  OIDC trusted-publisher workflow that accepts only attested wheel/sdist bytes
  from successful release CI for a published, default-branch-reachable tag.
  The npm publisher now enforces the same tag ancestry boundary.
- Reject credentialed wildcard CORS in the compatibility application, and
  require passwordless development login requests to have a literal-loopback
  peer, direct Host, and browser origin while rejecting proxy/public/production
  provider combinations.
- Redact and structurally bound browser console diagnostics before transmission;
  expand Dependabot to npm and GitHub Actions, fail npm audit from low severity,
  and inventory Pyodide's CPython, micropip, and Emscripten components in the
  verified vendored SBOM.
- Isolate static BFF registry failures to their canonical source files: unsafe,
  unreadable, malformed, or invalidly encoded files now export nothing without
  denying startup to unrelated applications, and can rejoin only after a full
  successful rescan. Valid policy and explicit MCP targets remain fail-closed.
- Restore the interactive BFF API documentation under the enforced CSP by
  packaging an exact, SHA-256-locked Swagger UI release in the Python wheel.
  Documentation assets are same-origin, explicit framework-manifest entries
  with the service instance UUID; no floating CDN scripts are executed.
- Remove first-party SHA-1 usage by deleting unreachable certificate/XML
  helpers and using SHA-256 for internal module labels, and stop requesting
  Microsoft's unused `offline_access` permission. Active bounded SAML
  validation and normal Microsoft login remain unchanged.
- Record accepted security architecture contracts for class-level BFF exports,
  same-origin browser code, and stateless cross-worker SAML, with a
  machine-readable disposition file mapped to enforced regression tests.
- Require HTTPS for explicitly enabled remote Redis/Upstash endpoints while
  retaining literal loopback HTTP for local emulators. Redis remains optional;
  signed-cookie sessions and load balancing do not depend on it.
- Restrict backend widget-wheel routes to the application's exact declared
  distribution/version plus `PYTINCTURE_DEV_WHEEL_VERSION`, preventing stale
  or arbitrary same-name wheels from becoming public while preserving the
  real-version-first, development-version-last fallback.
- Require exact allowed hosts and one canonical HTTPS origin whenever
  production authentication is enabled, and reject incomplete trusted-proxy
  configurations. Local HTTP authentication remains available through an
  explicit loopback-only development switch, with signed-cookie sessions and
  no Redis requirement.
- Bound direct app assets to real application entrypoints and explicit
  browser/public/favicon/widget declarations, added per-application public
  asset globs, permanently denied direct Python-file exposure, and sandboxed
  SVG/favicon responses against same-origin script execution. Public assets
  remain intentionally unauthenticated and Redis-free.
- Require statically discovered BFF export, policy, method, and stream
  decorators to have direct Pytincture import provenance, with source-order
  shadowing detection. The class-level export API and normal aliases remain
  unchanged, while same-named local or unrelated decorators can no longer
  create remotely callable operations.
- Run both checked-in quickstarts under real Pyodide in Chromium, Firefox, and
  WebKit during CI, exporting the standalone quickstart's verified,
  version-matched local runtime and Pyodide tree before serving it.

## 1.0.0rc2 — 2026-08-29

- Added absolute authenticated-session expiry, browser-bound login protection,
  CSRF-protected POST logout, strict Google identity verification, and explicit
  Microsoft tenant/issuer validation while retaining stateless signed-cookie
  operation without Redis or sticky sessions.
- Added baseline CSP/browser security headers, an explicit framework static
  manifest, safe generated-script literal handling, per-application redacted
  BFF documentation, and correct relative-import discovery.
- Unified the launcher on typed configuration, hid secrets from configuration
  representations, enforced strong previous signing keys, pinned CI actions,
  added CODEOWNERS, tracked generated browser bundles, and verified vendored
  Pyodide files with an SPDX SBOM and hashes.
- Scoped service workers and caches per application/release, limited interception
  to an explicit immutable framework-asset manifest, preserved unrelated caches
  and signed/cross-origin requests, and removed the runtime-wide `fetch` patch.
  Private, authenticated, cookie-setting, and credential-varying responses are
  never cached; application URLs remain clean while backend assets retain their
  instance UUID.
- Restricted browser installs to exact package pins or SHA-256-locked wheels,
  disabled unpinned/transitive bootstrap installs, and replaced recursive
  site-packages JavaScript evaluation with widget-owned hashed asset manifests.
- Discover service-mode browser entrypoints with AST and literal package
  metadata, so page and appcode requests never execute browser module top-level
  code with backend privileges.
- Enforced canonical no-symlink module access with no-follow reads, bound BFF
  registry entries to SHA-256 source digests, rejected cross-platform path
  traversal, and standardized every application route on non-reserved ASCII
  Python identifiers. Application names containing dots or hyphens must be
  renamed before 1.0.
- Added bounded local-login rate/field/hash-work controls; BFF admission,
  preparation, policy, execution, stream item/byte/idle/wall budgets; bounded
  cached appcode construction; and short optional remote-store deadlines with
  circuit breaking. Saturated workers now reject promptly and recover without
  requiring Redis or sticky sessions.
- Required JSON for state-changing BFF dispatcher requests and applied strict
  Origin and Fetch Metadata validation to authenticated and no-auth calls,
  blocking drive-by requests to loopback/private-network services while
  retaining clients that send no browser security headers.
- Scoped generated BFF calls and signed sessions to an application audience,
  replaced basename authorization aliases with exact packaged-module paths,
  enforced declared provider/issuer/tenant/role/operation predicates, and made
  policy-bearing exports fail startup when no enforcement hook is configured.
- Bound each SAML login to a signed, expiring HttpOnly handshake cookie, with
  exact `InResponseTo` validation and no Redis or process-memory dependency, so
  callbacks remain portable across load-balanced workers.
- Guarded SAML signature processing with a strict transform allowlist, bounded
  secure XML pre-validation, decoded-response limits, per-peer ACS throttling,
  and federated-auth qualification evidence for upstream python3-saml #447.
- Changed generated browser BFF and replay calls to same-origin relative URLs,
  preventing Host and forwarded-header values from entering executable Python,
  marked personalized appcode archives private and non-cacheable, added optional
  canonical-origin/allowed-host enforcement, and defaulted legacy proxy-header
  trust off.
- Restricted npm publication and retries to attested artifacts from successful
  release-triggered CI at the exact published tag and commit, with strict
  package/version/path validation and a protected release environment.
- Bound passwordless development login to the actual loopback network peer,
  ignored spoofable Host headers for that decision, and made the supported
  launcher default this mode to a loopback-only listener while rejecting
  routable binds.
- Recorded the partial rc1 publication state without treating the candidate as
  passed or starting the observation period before the npm artifact is
  available.

### Changed

- npm publication uses one OIDC trusted-publisher workflow for normal releases
  and exact retained-artifact retries, replacing the expired long-lived token.

## 1.0.0rc1 — 2026-08-28

### Added

- Stable Python, JavaScript, BFF v1, and `appcode.pyt` v1 contracts.
- Typed `PytinctureConfig` and isolated `create_app()` factory.
- Deterministic browser lifecycle events/errors and real Pyodide tests in
  Chromium, Firefox, and WebKit.
- Health/readiness probes, structured security logs, bounded BFF execution,
  production load smoke tests, and multi-worker shared-state validation.
- Minimal base installation, optional feature extras, reproducible artifact
  manifests/hashes, and CI-gated publishing.

### Changed

- Backend responsibilities are split into focused modules while legacy public
  imports remain compatible.
- Packaged application errors are reported instead of silently switching to
  inline mode.
- MCP is mounted only when enabled.
- The supported Starlette range starts at 1.6, removing the temporary
  dependency-audit exceptions for the patched 1.0 release line; development
  tests use Starlette's supported `httpx2` client path.

## 0.10.7

- Quieted the expected PyPI widget lookup failure before backend wheel fallback.

## 0.10.6

- Applied the service UUID only to backend-hosted cacheable files and kept
  micropip package-index URLs unchanged.
- Reused one process UUID and kept application navigation URLs clean.

## 0.10.5

- Added the 1.0 roadmap, baseline CI, and frontend runtime hardening.

## 0.10.0–0.10.4

- Hardened authentication, CSRF, BFF exposure, browser packaging, widget-wheel
  delivery, and SAML requested-authn-context compatibility.
- Restored verified local-user profile claims and browser logging compatibility.

See the [0.9-to-0.10 migration guide](docs/migrations/0.9-to-0.10.md) for the
breaking security defaults and the Git history for patch-level detail.
