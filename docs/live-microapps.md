# Live microapp installation (experimental, added in 1.0.2)

For automatic S3 selection, consolidated startup bundles, and multiple ECS replicas,
see [environment bundles](environment-microapps.md), an experimental opt-in addition available in 1.0.3.
The APIs below remain available with their existing behavior.

This opt-in path adds an approved app to a running environment without rebuilding
its image, restarting its Pytincture service, reloading an open browser, or
fetching a second WASM engine. The normal `create_app()` and app-folder path do
not change. Initial bundled apps still use their existing fast startup path.
Nothing is automatically installed merely because a wheel is present.

The current implementation supports **new, uniquely namespaced pure-Python
microapps using the existing Pyodide 0.29.3 browser runtime**. It is an experimental
API, not a production marketplace or a security sandbox. It does not add
live loading to MicroPython, support arbitrary native wheels, or silently replace
already imported Python packages. Upgrading a browser app already loaded into
the shared interpreter explicitly requires a page reload in this first version.
Backend versions can coexist and the catalog can be rolled back without a restart.

## What happens during installation

```mermaid
sequenceDiagram
    participant P as Portal / approval API
    participant M as Live microapp host
    participant W as Versioned BFF worker
    participant B as Existing browser / Pyodide
    P->>M: Approved backend wheel + browser wheel + hashes
    M->>M: Stage and verify files off the request event loop
    M->>W: Start a separate backend process
    W-->>M: Health ready
    M->>M: Atomically save catalog revision
    B->>M: Poll authorized catalog
    M-->>B: New app, hashes and versioned BFF URL
    B->>M: Download browser wheel only
    B->>B: Verify, import and mount using existing interpreter
    B->>W: Call BFF through the host's versioned proxy
```

A wheel is the delivery container; this does not rewrite the running Python/WASM
binary. The shared interpreter receives the new app files. There is no browser
package-index resolution or automatic `micropip` download: the browser adapter
uses Pyodide's archive extraction after checking the complete wheel hash.

## Artifact contract

The installation requires **two different, approved artifacts**:

1. A private backend wheel with the [packaged-app manifest](packaged-microapps.md).
   Its existing app directory and BFF source remain on the server.
2. A separate browser wheel containing only browser-safe Python code/resources,
   under a unique top-level namespace such as `customer_orders_ui`. Declare its
   entrypoint as `customer_orders_ui:mount`. Do not put backend source, secrets,
   or a `pytincture-app.json` backend manifest into this wheel.

Use standard Python wheel builds for each artifact. The browser wheel currently
must have no `Requires-Dist` dependencies: resolve/vendor browser dependencies into
its unique namespace at build time, or use APIs deliberately supplied by the
platform. Never install conflicting packages over the platform's initial bundle.
The server checks pure-Python wheel tags, bounded archive sizes, path traversal,
symlinks, overlapping files, top-level modules named like standard-library
modules or `pytincture`, and the packaged backend inventory. With the sandbox
on (the default) the worker never puts the release on its import path; only the
confined fork server and its children can import release code. The browser
checks runtime compatibility, total file hash/size, and existing module names
before extracting or importing code. Hashes prove consistency with the supplied
approved digest; they are not an approval signature.

Every byte in a browser wheel or aggregate is visible to the browser user,
including when it is loaded alongside WASM. Keep BFF implementations in the
private backend wheel. Browser calls use `context.callBff(...)`; the downloaded
wheel is verified and served unchanged. Generate proxies before approving it,
using the build step below.

The controller rejects recognized BFF implementations, server-side Pytincture
imports, copies of known private BFF definitions, sensitive file paths, bytecode
and nested code archives before publishing a browser wheel. Restored wheels and
prebuilt aggregates are checked too; aggregates must contain exactly the files
from the selected browser wheels. Invalid artifacts fail installation/startup
and are not advertised or signed for S3 delivery. Approved artifacts are never
silently modified. These static checks cannot identify every business function
or an embedded secret: review the explicit browser build output before approval,
and never place backend helpers or credentials in it.
If an older artifact is rejected on upgrade, build a browser-only replacement
with a new version and digest, approve it, and update the environment selection.
Validation cannot revoke files already downloaded or signed URLs already issued.

Source filtering does not hide data returned by a BFF endpoint. Class-level BFF
exports include public members under the existing BFF contract; keep credentials
in private attributes or server configuration and enforce server authorization.

Optional backend dependency wheels must also be explicitly supplied with hashes.
No network dependency resolution runs during installation. Missing dependencies,
native platform wheels and unsupported install schemes are rejected. Each worker
has release-specific package paths plus the host's installed framework environment;
it is a separate process, not a separately secured tenant or container. The process
shares its service account, filesystem permissions and inherited environment.
Only install backend code trusted within that environment's security boundary.

### Generate the browser wheel

The generator and browser-code checks are planned for **1.0.4**. To try them
before publication, install this checkout with
`python -m pip install '.[microapps]'`.

In the trusted publishing/build job, fetch the approved private backend wheel
with the job's credentials, then run:

```sh
pytincture-build-microapp-browser \
  --backend-wheel ./private/customer_orders-0.3.0-py3-none-any.whl \
  --backend-sha256 "$APPROVED_BACKEND_SHA256" \
  --namespace customer_orders_ui \
  --entrypoint client:mount \
  --output-directory ./browser \
  --resource styles/orders.css
```

`client:mount` is a UI function `mount(context)` in the backend wheel's inventoried
app resource directory. It can import BFF classes normally and await their
generated methods, for example `await Data().read_async()`. The builder parses
the UI import graph without executing app code, replaces entire decorated BFF
modules with proxies, and leaves their imports, helpers, constructors, constants,
docstrings and default values on the server. Proxies omit unspecified arguments
so the backend applies its real defaults. BFF package initializers are replaced
with empty browser parents; put UI initialization in separate UI modules.

The resulting wheel contains one unique namespace, a mount/unmount wrapper and
release-bound transport through `context.callBff`. Its version comes from the
verified backend wheel. The JSON result supplies `wheel`, `sha256`, `entrypoint`
and `runtime_version`. Review and approve these exact bytes, upload only this
wheel to the browser artifact location, and put its digest/entrypoint in the
environment manifest. Initial aggregates and later live downloads both use this
same artifact. Do not expose the input private wheel or a whole backend package.

The Python API is
`pytincture.microapps.browser_wheel.build_browser_wheel(backend, output_directory,
namespace=..., entrypoint=..., files=(), resources=())`, returning `BrowserArtifact`.
Only selected resources and statically discovered UI imports are copied. Vendor
compatible browser dependencies into that app resource tree. UI entrypoints and
BFF classes must be in separate modules. Generated proxies support POST methods,
including `@bff_stream` methods, which return an async iterator as in other
browser builds (`async for item in Data().feed():`); await async server methods or
generated `*_async` methods. Unsupported methods, dynamic imports and unsafe public declarations
fail the build rather than falling back to copying backend source. Existing
hand-built browser wheels using `context.callBff` remain supported.

## Host integration

Install the explicit server extra first; the base install does not acquire the
HTTP client used by the opt-in live host:

```sh
pip install "pytincture[microapps]==1.0.3"
```

Keep your existing base app, then explicitly wrap it:

```python
from pytincture import PytinctureConfig, create_app
from pytincture.microapps import LiveMicroappManager, create_microapp_host
from my_platform.auth import authorize_microapp  # your verified session/environment policy

config = PytinctureConfig.from_env()
manager = LiveMicroappManager("/var/lib/tenzyn/microapps", config)
app = create_microapp_host(
    create_app(config),
    manager,
    authorize=authorize_microapp,
)
```

Run `uvicorn service:app --workers 1`. The host's ASGI lifespan starts/restores the
manager and stops child workers on shutdown. A process-level file lock prevents
two controllers from opening the same store. This implementation targets POSIX
Linux/macOS; use ECS/Linux for deployment. The persistent store must be private,
writable only by the service account and preserved across controller restarts.
Staged backend source is made read-only before worker startup, including when
`require_readonly_modules_path` is enabled. Worker logs are stored under its release
directory; protect them as server logs.
The default cap is 32 retained releases, configurable up to 256; old versions count
toward the cap. There is no automatic worker GC or crash-restart supervisor yet.
Dead workers are omitted from the catalog and their BFF routes return 503; an
explicit reinstall of that approved release can restart its worker.

`authorize(scope, app_id)` must return `True`, or await `True`, only after verifying
the caller's platform session and environment membership. `app_id=None` means
catalog access. It is called again for each catalog app and for every artifact/BFF
request. Base-app middleware has not run at that point: do not assume a populated
`scope['session']`, trust a client-supplied environment id, or use `lambda: True`
in production. Integrate your platform's real authentication verifier.

The host also verifies who is calling each BFF route; workers never do. With a
PyTincture base app, it runs the base app's own session middleware around the
proxy and checks the session exactly as the base app's BFF routes do: expiry,
revocation, the browser-request rules and CSRF for writes. It also checks BFF
bearer tokens, and it slides the session cookie on the response. A platform with
its own login passes `identify` instead, and checks CSRF for its cookie-based
writes there:

```python
async def identify_user(scope):
    # Return the verified user as a dict for this BFF call, or None for anonymous.
    return await my_platform_auth.verified_user(scope)

app = create_microapp_host(base, manager, authorize=authorize_microapp, identify=identify_user)
```

If the PyTincture base app is wrapped in ASGI middleware, the wrapper hides the
app's state, so pass the PyTincture app too. The host then verifies sessions with
that app's verifier and key:

```python
base = create_app(config)
app = create_microapp_host(MyMiddleware(base), manager, authorize=authorize_microapp,
                           pytincture_app=base)
```

The host forwards only that identity, in a header the worker accepts only with its
private token. The user dict becomes the BFF class's `_user`, as on a standalone
app, and policies, per-application admission and `@bff_external` scopes still
apply in the worker. A host with no PyTincture app (as `base_app` or `pytincture_app`) and no
`identify` forwards no identity, and logs a warning at startup: its workers see
anonymous callers.

The API routes are beneath `/_microapps` (configurable as one path segment):

- `GET /_microapps/catalog`: filtered environment app catalog, `private, no-store`.
- `GET /_microapps/releases/{app_id}/{release_id}/browser/{wheel}`: only the
  approved browser wheel, with the same environment authorization.
- `/_microapps/releases/{app_id}/{release_id}/backend/{application}/classcall/...`:
  BFF-only proxy into that release's private loopback worker. The host verifies
  the caller and forwards the verified identity and the original client/scheme
  information. It never forwards cookies, `Authorization`, CSRF or request-proof
  headers, and it drops any cookie the worker sets. BFF policies remain active in
  the worker. Private worker access also requires an internal token.

### Install from the portal's trusted control plane

There is intentionally **no public upload or install HTTP endpoint**. After your
portal validates approval and environment permissions, download the exact approved
artifacts using its AWS role and call this Python API on the controller's event loop:

```python
from pytincture.microapps import WheelArtifact, BrowserArtifact

release = await manager.install(
    "customer-orders",
    WheelArtifact("/staging/customer_orders_backend-0.3.0-py3-none-any.whl", approved_backend_sha256),
    BrowserArtifact(
        WheelArtifact("/staging/customer_orders_ui-0.3.0-py3-none-any.whl", approved_browser_sha256),
        entrypoint="customer_orders_ui:mount",
    ),
    approval_id=approved_record_id,
    # dependencies=(WheelArtifact(..., approved_dependency_sha256),),
)
```

Settings the app's BFF code reads from `os.environ` are approved with the release
and passed as `settings`, a mapping of names to string values:

```python
release = await manager.install("customer-orders", backend, browser, approval_id=approved_record_id,
                                settings={"ORDERS_API_URL": "https://orders.internal.example"})
```

Names match `[A-Z][A-Z0-9_]*` and can't be one the framework uses, such as a
configuration variable or a `PYTINCTURE_`, `BFF_`, `AUTH_`, `SAML_`, `PYTHON` or
`LD_` name. Values total at most 64 KiB. Settings are part of the release, so
installing the same wheels with new values starts a new worker. A sandboxed release
gets them without a separate `sandbox_policy` grant.

Workers never get the platform's secrets: not the session key or previous keys,
provider secrets, SAML settings, Redis or diagnostic tokens, nor the base app's
`environment` passthrough. They get the non-secret configuration, such as limits,
allowed hosts and admission rules, and a random key of their own. Their process
environment is only `PATH`, `LANG`, `LC_ALL`, `TZ`, `TMPDIR` and the approved
settings. **This is a breaking change:** an app that read a variable from the
host's environment now needs it approved as a setting.

The `approval_id` is an audit reference, not authorization by itself. Obtain hashes
and artifact locations from your authenticated review record, not from arbitrary
browser request parameters. The platform still owns review, promotion, entitlement,
S3 access and any protected management API that invokes this method.

Only a ready worker advances the catalog. Failed staging/readiness leaves the
active selection unchanged. Old release routes stay available for old tabs.
To select an installed previous version:

```python
await manager.activate("customer-orders", previous_release_id)
```

The worker health check proves service startup; validate business behavior in your
review pipeline. Activation is not a substitute for testing the app's operations.

### Sandboxing and declared access

`LiveMicroappManager` runs each release's BFF calls in sandboxed child processes
by default. Each child is confined by Landlock and seccomp. It can't read
PyTincture's files or secrets, open network connections, or start processes,
and it gets a private scratch folder per call. `start()` refuses to run on a
kernel without Landlock, and names the opt-out:

```python
manager = LiveMicroappManager(store, config)                  # sandboxed
manager = LiveMicroappManager(store, config, sandbox=False)   # unconfined, e.g. development on macOS
```

An app that needs more, such as a shared folder, an environment variable, a TCP
port or a preloaded driver, declares it in its manifest when the backend wheel is
built (see [packaged microapps](packaged-microapps.md#build-a-versioned-app-wheel)).
The platform reads the request before approving it, and grants it at install:

```python
from pytincture.microapps import read_sandbox_request

request = read_sandbox_request(backend)   # checks the SHA-256; nothing is unpacked or imported
# {"read_paths": ["/srv/shared/reports"], "write_paths": [], "environment": ["REPORTS_API_URL"],
#  "tcp_connect_ports": [8000], "preload": ["reports_driver"]}
release = await manager.install("reports", backend, browser, approval_id=record_id,
                                sandbox_policy=approved_subset_of_request)
```

A grant can be the declared value, or for paths a folder inside a declared one.
A read grant may sit inside a declared read or write path, and a write grant only
inside a declared write path. Anything else is refused, at install and again at
every `start()`, before a worker starts, for example:

```text
Microapp reports release 0.3.0 is granted access it doesn't declare:
environment: SECRET_KEY
```

An `environment` grant copies a variable from the worker's own environment, which
holds only the release's approved `settings` (see the install section below). Those
reach sandboxed code without a grant, so a variable the app needs is approved as a
setting.

Declaring access grants nothing by itself: without `sandbox_policy`, a release
gets no extras. Sandboxed children all run as PyTincture's user, so the kernel
is the only boundary. Use this for in-house and reviewed apps, not untrusted
third-party code.

## Browser integration with the existing fast bundle

`runTinctureApp()` still returns its existing Pyodide runtime. Pass it to the
opt-in browser client after the base application starts. The built runtime exposes the asynchronous factory
`window.createPytinctureMicroappClient(options)`; the source module also exports `MicroappClient`.

```javascript
const runtime = await runTinctureApp(yourExistingStartupConfig);
const microapps = await window.createPytinctureMicroappClient({
    runtime,
    catalogUrl: '/_microapps/catalog',
    pollMs: 15000,
    onCatalog: catalog => updateAppMenu(catalog.apps),
    onError: error => showInstallError(error),
    // If not using Pytincture's configured CSRF cookie, provide your own reader:
    // csrfToken: () => readPlatformCsrfToken(),
    // bundledApps: {'customer-orders': exactReleaseIdAlreadyInInitialBundle},
});
await microapps.start();

// When the user opens a newly listed app:
await microapps.mount('customer-orders', document.getElementById('app-content'));
// When closing it:
await microapps.unmount('customer-orders');
// On platform shutdown:
microapps.stop();
```

Polling and tab focus refresh discover additions. Discovery updates the menu;
opening an app triggers its verified download/import. `install(id)` can explicitly
prefetch it. If `bundledApps` identifies the exact same release already present,
the client skips downloading and reinstalling it. A changed runtime or conflicting
namespace causes an explicit error; the existing platform remains running.

A browser entrypoint can be plain Python using the JS context:

```python
async def mount(context):
    value = await context.callBff("services.py", "Data", "read")
    context.root.textContent = f"Live value: {value}"

# Optional; release UI resources, event handlers and tasks here.
async def unmount(context):
    pass
```

`context.callBff(module, class_name, method, args=[], kwargs={})` currently supports
JSON POST calls to that exact release. `context.streamBff(module, class_name, method,
args=[], kwargs={}, {raw})` makes the same request for a `@bff_stream` method and
returns a reader: `next()` resolves to a JSON string, `{"done": false, "value": ...}`
or `{"done": true}`, and `close()` stops the stream and aborts the request. NDJSON
streams give one value per item; raw streams give text as it arrives, with no item
boundaries. Streams also work in sandboxed microapps. The microapp wheel generator binds its
proxies to these APIs; existing whole-app proxies are not silently retargeted. Arbitrary
HTTP methods need a later context extension. `context.addCleanup(fn)`
registers teardown callbacks; normal Pyodide `create_proxy`/destroy rules still
apply to other callbacks retained by DOM/widget APIs. Unmounting clears the host
container and runs cleanup, but does not pretend to unload Python modules safely.
Shared-runtime apps are trusted participants, not isolated from the platform DOM.

## ECS/S3 topology without environment redeployment

Keep the base image and initial browser bundle built per environment as today.
An app addition does not rebuild either one. The controller stages the separate
approved wheel files in its durable store and starts the new BFF process live.
S3 is artifact storage; the browser downloads its approved wheel through the
existing same-origin host. **CloudFront is not required.**

For a single ECS task, run the optional controller/host once with a durable volume.
For multiple platform ECS tasks, route `/_microapps/*` consistently to a dedicated
single-owner microapp host/service through your existing ingress. The portal must
invoke that controller, not a random replica. Do not launch independent catalogs
on every task, assume a shared S3 folder provides worker coordination, or run this
with multiple Uvicorn workers. Distributed leases, replica reconciliation,
per-app containers, failover and independent autoscaling remain future work.
Use shared authentication/revocation storage where your deployment requires it.
The host checks sessions and their revocation, so workers need no session
configuration, and the manager no longer requires a `session_secret`. The base app
still needs one for its own login.

One-time BFF request proofs (`ENABLE_BFF_REPLAY_TOKENS`) don't apply to live
microapp routes: the microapp client never gets proofs, so workers don't ask a
verified caller for one. Session, CSRF and browser-request checks still run at
the host.

Deploy the host capability once. Subsequent supported pure-Python app additions
use the live API without image rebuild/redeployment. Apps requiring new native or
incompatible runtime dependencies need a separately prepared deployment/runtime;
this first installer rejects them rather than mutating the platform environment.
This long-running process model is intended for ECS/services, not Lambda workers.
Existing Lambda startup/packaged-app paths remain available unchanged.

## Run the acceptance test

```sh
uv run --frozen --extra dev python -m pytest -q tests/test_live_microapps.py
cd pytincture/frontend
npx playwright test --config playwright.microapps.config.mjs
```

The browser acceptance test uses real vendored Pyodide and real BFF subprocesses.
It opens the platform **before** installation, activates an app, observes the menu
update, mounts the UI and gets `42` from its BFF. It asserts no page navigation,
no second WASM download, and preservation of the original interpreter's state.
The loopback fixture's `/test-only-install` endpoint is test-only and is never
part of the library host. For manual inspection run
`.venv/bin/python tests/live_microapp_server.py`, open `http://127.0.0.1:41839`,
then POST to that loopback fixture endpoint from another terminal.
