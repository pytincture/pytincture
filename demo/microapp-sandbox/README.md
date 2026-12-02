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
   no secrets. It preloads the framework and libseccomp.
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

## System microapps

Some microapps need more access. The platform grants it per release when it
installs the app, from its own approval record. A wheel can't grant itself
anything:

```python
from pytincture.backend.sandbox import SandboxPolicy

await manager.install(
    "system-probe", backend, browser, approval_id="...",
    sandbox_policy=SandboxPolicy(
        read_paths=("/srv/demo-shared/reports",),   # read-only folders or files
        write_paths=(),                              # read-write folders
        environment=("DEMO_SYSTEM_API_URL",),        # variables passed through by name
        tcp_connect_ports=(8000,),                   # outbound TCP to these ports only
    ),
)
```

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

`install.py system` installs the same probe built as a "system" app, granted
the shared reports folder, `DEMO_SYSTEM_API_URL` and port 8000. In the
browser, both apps get 17 of 17 checks as expected:

| Check | standard | system |
|---|---|---|
| Read the shared reports folder | blocked | allowed |
| Read `DEMO_SYSTEM_API_URL` | blocked | allowed |
| Open a TCP connection to PyTincture (port 8000) | blocked | allowed |
| Open a TCP connection to another port (9) | blocked | blocked |
| Create a UDP socket | blocked | blocked |
| Read the secret file or `DEMO_SECRET_TOKEN` | blocked | blocked |
| Everything else in the table below | blocked | blocked |

Open design questions: whether an app should declare the access it needs in
its manifest (so reviewers approve a visible request), whether "fully trusted,
no sandbox" should be a policy option, and how to grant hosts rather than
ports. Hostnames also need DNS, which uses UDP; this spike only allows
connecting by IP address.

## Results

Standard microapp, Linux 7.3 (Landlock ABI 11), rootless Podman 5, x86_64.
These are the original 13 checks; the 4 network and grant checks are above.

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
- **Shared scratch:** one scratch folder per release, shared by all users'
  calls. There is no disk quota.
- **Process count:** children may still fork (threads need clone). Only allowing
  thread-style clones would stop fork bombs.
- **Per-call imports:** each call imports the BFF module again, because importing
  it in the fork server would run app code unconfined. A per-release "zygote"
  could confine itself first, import the module once, then fork per call.
- **Streaming:** not supported, as in the existing isolated mode.
- **The worker still holds the session secret** (it verifies sessions). The
  sandbox keeps children out of the worker's memory and environment; it does
  not remove the secret from the worker.
