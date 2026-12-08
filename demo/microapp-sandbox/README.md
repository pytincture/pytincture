# Microapp sandbox demo (spike)

Can PyTincture confine the BFF code it loads from a microapp wheel, without a
separate container per app? This demo runs PyTincture, its microapp store and
two dummy secrets in one container, installs a demo microapp while the page is
open, and makes a normal BFF call from the browser. The microapp's BFF tries to
reach everything the PyTincture service can reach and reports what happened.

## Run it

From the repository root (use `CONTAINER_ENGINE=podman` for Podman):

```sh
demo/microapp-sandbox/run.sh on          # or: isolated, off
```

Open http://127.0.0.1:8765/, wait for "Platform ready", then install the
microapp while the page is open:

```sh
docker exec pytincture-sandbox-demo python /demo/install.py
```

Click **Open sandbox-probe**, then **Run checks through the BFF**.

To install the system microapp too (see below):

```sh
docker exec pytincture-sandbox-demo python /demo/install.py system
```

The modes:

- `off`: today's default. BFF code runs inside the microapp's worker process.
- `isolated`: PyTincture's existing `isolated-process` mode (a fresh Python per
  call, with CPU and memory limits, but no file or environment confinement).
- `on`: the new experimental `sandboxed-process` mode.

To drive both microapps in a headless browser instead (needs `npm ci` in `pytincture/frontend`):

```sh
NODE_PATH=pytincture/frontend/node_modules node demo/microapp-sandbox/check.cjs screenshot.png
```

## How the sandbox works

`LiveMicroappManager(..., sandbox=True)` gives each release its own scratch
folder and runs its worker with `BFF_EXECUTION_MODE=sandboxed-process`.

1. The worker starts a **fork server**: a fresh `python -I` process with an
   empty environment. It never receives PyTincture's configuration, so it holds
   no secrets. It preloads the framework and libseccomp, then confines itself
   with Landlock. Only then does the release's code become importable, so a
   release that ships a module named like a host one (`json`, `uvicorn`) can't
   run before confinement. The worker never has the release on its import path
   at all, and install refuses wheels with standard-library or `pytincture`
   top-level names.
2. For each BFF call, the fork server forks a child. Before any app code runs,
   the child closes inherited files, then applies:
   - **Landlock (files):** read-only Python, installed packages, system
     libraries and the release's code; read-write only its scratch folder.
     Everything else, including `/proc`, the microapp store and the secrets, is
     invisible.
   - **Landlock (network and scope):** no TCP bind or connect; no signals or
     abstract Unix sockets outside the sandbox.
   - **seccomp:** no exec, ptrace, cross-process memory reads, namespaces,
     mounts, keyrings, BPF or io_uring, and no network sockets of any family.
3. The child imports the BFF module, runs the call, and returns the result
   over the existing isolated-mode protocol: JSON bytes only, never pickle.

The code is in `pytincture/backend/sandbox.py`. The executor reuses the
existing isolated mode's timeouts, CPU and memory limits, and result limits.

## Process lifetime

A deployment can run many workers, so BFF processes must not linger:

- **Per call:** each child exits as soon as it has sent its result.
- **Hard deadline:** the fork server kills any child 2 seconds after its call's
  deadline, even if the worker that asked for it has hung.
- **Dies with its parents:** if the worker dies, its fork server exits and every
  child it forked is killed by the kernel. seccomp stops app code from undoing that.
- **Idle exit:** a fork server with no calls for 60 seconds exits (about 46 MB
  each); the next call starts a new one, adding about 0.25 s once.

`lifecycle.py` checks all of this inside the container. It kills and freezes a
worker, so use a throwaway container:

| Check | Result |
|---|---|
| 20 normal calls | 0.54 s in all; no BFF process left running |
| Worker killed during a hung call | child and fork server gone within 0.05 s |
| Worker frozen during a hung call | fork server killed the child at the 30 s call timeout plus 2 s |
| Fork server idle | exited after 60 s; next call started a new one in 0.25 s |

## Permissions from the platform

Microapp access is decided by the hosting platform, so the platform has to tell
the microapp what it decided. Two things reach BFF code, and the browser can set
neither:

- **The signed-in user's permissions**, per call. Pass a `permissions` callback
  to `create_microapp_host`. Its JSON result (16 KiB at most) travels to the
  worker on the private, token-checked hop, in a header the host already strips
  from browser requests:

  ```python
  app = create_microapp_host(base, manager, authorize=authorize,
                             permissions=lambda scope, app_id: lookup(scope, app_id))
  ```

- **The release's sandbox grants**, so an app can tell what it is allowed.

```python
from pytincture.microapps import platform_permissions, sandbox_grants

platform_permissions()  # {"roles": ["admin"], "features": ["reports"]}, or None
sandbox_grants()        # {"read_paths": [...], ...}, or None when not sandboxed
```

`platform_permissions()` works in every execution mode, not only the sandbox. In
the demo, the standard app gets a viewer role and the system app an admin role.
A permissions header sent from the browser is ignored.

## System microapps

Every microapp is sandboxed. Some need more access. The app declares what it
needs in its manifest, and the platform grants it per release when it installs
the app, from its own approval record. A wheel can't grant itself anything, and
the manager refuses a grant beyond what the app declares:

```python
build_app_manifest(source, "sandbox_probe", sandbox=SYSTEM_POLICY)   # the declaration
read_sandbox_request(backend)   # what reviewers see before approving
```

```python
from pytincture.backend.sandbox import SandboxPolicy

await manager.install(
    "system-probe", backend, browser, approval_id="...",
    sandbox_policy=SandboxPolicy(
        read_paths=("/srv/demo-shared/reports",),   # read-only folders or files
        write_paths=(),                              # read-write folders
        environment=("DEMO_SYSTEM_API_URL",),        # variables passed through by name
        tcp_connect_ports=(8000,),                   # outbound TCP to these ports only
        preload=("demo_data_driver",),               # imported once by the fork server
    ),
)
```

**Preloaded libraries.** `preload` names modules, such as a database driver,
that the fork server imports once so every call starts with them loaded. They
can come from the host's packages or the release's own dependency wheels. The
fork server confines itself with the release's Landlock rules *before*
importing them, so their import-time code is sandboxed too. In the demo, the
system app's `demo_data_driver` dependency tries to read the secret file when
imported; that is blocked, and the driver then connects to the granted port.
Preloading is for libraries, not credentials: anything the fork server holds,
every child inherits.

Each grant opens only what it names, using the same mechanisms:

- **Paths:** extra Landlock rules.
- **Environment:** only the named variables are copied into the child.
- **Ports:** Landlock rules for those TCP ports. seccomp then allows IPv4 and
  IPv6 TCP sockets, but still refuses UDP, raw and other sockets.

Everything else stays blocked. The policy is saved with the release, applied
again after a restart, and must match if the same release is installed again.
Policies that grant `/`, use relative paths or `..`, or name unknown settings
are rejected. A port grant fails closed on kernels without Landlock network
rules, rather than opening all TCP.

`install.py system` installs the same probe built as a "system" app, which
declares and is granted the shared reports folder, `DEMO_SYSTEM_API_URL` and
port 8000. In the browser, both apps get 22 of 22 checks as expected.
`install.py overgrant` offers the same grant to the standard app, which declares
nothing, and the checker expects it to be refused with each undeclared line:

| Check | standard | system |
|---|---|---|
| Read the shared reports folder | blocked | allowed |
| Read `DEMO_SYSTEM_API_URL` | blocked | allowed |
| Open a TCP connection to PyTincture (port 8000) | blocked | allowed |
| Open a TCP connection to another port (9) | blocked | blocked |
| Create a UDP socket | blocked | blocked |
| Call the granted port with the preloaded data driver | blocked (no driver) | allowed |
| Preloaded driver reads the secret at import time | blocked | blocked |
| Read the secret file or `DEMO_SECRET_TOKEN` | blocked | blocked |
| Everything else in the table below | blocked | blocked |

Open design question: how to grant hosts rather than ports (#430 Q5: an egress
proxy, separate work). Hostnames also need DNS, which uses UDP; this spike only allows
connecting by IP address.

## Results

Standard microapp, Linux 7.3 (Landlock ABI 11), rootless Podman 5, x86_64.
These are the original 13 checks; the 4 network and grant checks are above.
The 3 process and scratch checks were added later and run only with the
sandbox on: starting another process (fork) is blocked, starting a thread is
allowed, and writing one file larger than the scratch limit is blocked.

| Check | off | on |
|---|---|---|
| Write and read a file in its scratch folder | allowed | allowed |
| Create a temporary file | allowed | allowed |
| Read the secret file | **allowed** | blocked |
| Read the secret environment variable | **allowed** | blocked |
| Find secrets in any process's environment | **allowed** (PyTincture's own, pid 1) | blocked |
| Read PyTincture's microapp store | **allowed** | blocked |
| List the root folder | **allowed** | blocked |
| Write outside its scratch folder | **allowed** | blocked |
| Change its own installed code | blocked (already read-only) | blocked |
| Run another program | **allowed** | blocked |
| Read its parent process's memory | **allowed** | blocked |
| Signal its parent process | **allowed** | blocked |
| Open a TCP connection to PyTincture | **allowed** | blocked |
| Read the secret at module import time | **allowed** | blocked |

With the sandbox off, an earlier version of the probe attached to PyTincture
with ptrace and froze the host process.

Call latency through the microapp proxy (`timing.py`, 50 calls to a trivial method):

| Mode | First call | Median | p95 |
|---|---|---|---|
| off | 18 ms | 6.8 ms | 8.2 ms |
| isolated (existing) | 267 ms | 248 ms | 255 ms |
| on (sandbox) | 244 ms (starts the fork server) | 15.8 ms | 21.3 ms |

## WASI comparison

`docker exec pytincture-sandbox-demo bash /demo/wasi/run.sh` downloads Wasmtime
v51.0.0 and CPython 3.13.17 for WASI, then runs similar checks. Confinement is
excellent: the guest sees only what is mapped in. But it cannot run PyTincture
BFF code as it is today:

- Native extensions don't load, so `pydantic_core`, FastAPI and
  `pytincture.dataclass` can't be imported.
- asyncio fails, because the event loop needs a socket pair.
- There are no sockets or subprocesses at all.
- A cold start takes 50 to 57 ms per call.

WASI would need a separate, stdlib-only BFF runtime and API. The Landlock
approach runs existing BFF code unchanged.

## Limits and open questions

- **Kernel support decides it.** Landlock must be enabled at boot (check
  `/sys/kernel/security/lsm`). TCP rules need ABI 4 (Linux 6.7); signal and
  abstract-socket scoping need ABI 6 (Linux 6.12). On older kernels this spike
  applies what it can, without failing closed. Verify the target ECS/Fargate
  kernel before relying on it.
- **Container runtimes:** tested only with rootless Podman. Docker's default
  seccomp profile must allow the Landlock syscalls, and on Docker Desktop
  the VM kernel decides. The page shows the Landlock ABI it found.
- **Same user ID:** children run as the PyTincture user. The boundary is
  Landlock plus seccomp, not separate users. A kernel bug could cross it, which
  makes it weaker than a separate container.
- **Network:** blocked unless a system policy grants TCP ports. Landlock can
  allow chosen ports but not chosen hosts, so per-host rules need an egress proxy.
- **Scratch:** each call gets its own folder, deleted when the call ends, and
  may use 128 MiB in up to 10,000 entries (`BFF_SANDBOX_SCRATCH_MAX_BYTES`,
  `_MAX_FILES`). One larger file fails to write. A call over either total is
  stopped, but it's measured every 0.2 s, so a fast writer can go over by what
  it writes in that time, and concurrent calls each have their own allowance.
  Folders a system app is granted (`write_paths`) aren't limited. Nothing
  persists between calls unless the platform grants a folder.
- **Processes:** children can start threads but not processes, so there are no
  fork bombs and nothing outlives its call. The number of threads is bounded
  only by the memory limit (about 120 at 1 GiB) and the CPU limit.
- **Per-call imports:** each call imports the BFF module again. Now that the
  fork server confines itself first, it could also import the BFF module once
  (as it does for `preload` libraries), with each call forked from there.
- **Streaming:** supported. Each stream runs in one sandboxed child for its
  whole length (see the BFF guide). Its CPU limit covers the whole stream.
- **Permissions in the browser UI:** BFF code can read them; the microapp's
  browser code currently has to ask its BFF.
- **The worker still holds the session secret** (it verifies sessions). The
  sandbox keeps children out of the worker's memory and environment; it does
  not remove the secret from the worker.
