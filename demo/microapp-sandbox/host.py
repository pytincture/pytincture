"""PyTincture host for the microapp sandbox demo. Run only inside the demo container."""

import csv
import hashlib
import io
import os
import platform
import shutil
import tempfile
import zipfile
from pathlib import Path

import uvicorn
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse
from fastapi.staticfiles import StaticFiles

import pytincture
from pytincture import PytinctureConfig
from pytincture.microapps import (BrowserArtifact, LiveMicroappManager, WheelArtifact,
                                  create_microapp_host)
from pytincture.backend.sandbox import SandboxPolicy
from pytincture.microapps.browser_wheel import build_browser_wheel
from pytincture.packaged_apps import build_app_manifest

# on: sandboxed children; isolated: PyTincture's existing per-call child
# process without confinement; off: the default, BFF code runs in the worker.
MODE = os.environ.get("DEMO_SANDBOX", "on")
if MODE not in {"on", "isolated", "off"}:
    raise SystemExit("DEMO_SANDBOX must be on, isolated or off")
SANDBOX = MODE == "on"
APP_SOURCE = Path(__file__).resolve().parent / "app"
DRIVER_SOURCE = Path(__file__).resolve().parent / "driver"
STORE = Path("/var/lib/pytincture/microapps")
FRONTEND = Path(pytincture.__file__).resolve().parent / "frontend"
VERSION = "0.1.0"
# The platform's approval record would hold this grant. The system app's manifest
# declares the same access, and the manager refuses any grant beyond what an app
# declares. Every microapp is sandboxed; a system app gets named extras, including
# libraries the fork server preloads (confined) for its data connections.
SYSTEM_POLICY = SandboxPolicy(read_paths=("/srv/demo-shared/reports",),
                              environment=("DEMO_SYSTEM_API_URL",), tcp_connect_ports=(8000,),
                              preload=("demo_data_driver",))
PROFILES = {"standard": ("sandbox-probe", "sandbox_probe"),
            "system": ("system-probe", "system_probe"),
            # The standard app, declaring nothing, offered the system grant: refused.
            "overgrant": ("overgrant-probe", "overgrant_probe")}

config = PytinctureConfig(modules_path=str(APP_SOURCE),
                          bff_execution_mode="isolated-process" if MODE == "isolated" else "trusted-thread")
manager = LiveMicroappManager(STORE, config, sandbox=SANDBOX)
base = FastAPI()
base.mount("/frontend", StaticFiles(directory=FRONTEND))


def _wheel(directory, name, files):
    """Write a minimal pure-Python wheel, as the live microapp tests do."""
    info = f"{name}-{VERSION}.dist-info"
    content = {**files,
               f"{info}/METADATA": f"Metadata-Version: 2.1\nName: {name}\nVersion: {VERSION}\n",
               f"{info}/WHEEL": "Wheel-Version: 1.0\nRoot-Is-Purelib: true\nTag: py3-none-any\n"}
    record = io.StringIO()
    writer = csv.writer(record)
    for path in [*content, f"{info}/RECORD"]:
        writer.writerow([path, "", ""])
    content[f"{info}/RECORD"] = record.getvalue()
    path = Path(directory) / f"{name}-{VERSION}-py3-none-any.whl"
    with zipfile.ZipFile(path, "w") as archive:
        for relative, text in content.items():
            archive.writestr(relative, text)
    return WheelArtifact(path, hashlib.sha256(path.read_bytes()).hexdigest())


def _build_artifacts(staging, profile):
    _app_id, name = PROFILES[profile]
    source = Path(staging) / "source"
    shutil.copytree(APP_SOURCE, source)
    probe = source / "probe.py"
    probe.write_text(probe.read_text().replace('PROFILE = "standard"', f'PROFILE = "{profile}"'))
    build_app_manifest(source, "sandbox_probe",
                       sandbox=SYSTEM_POLICY if profile == "system" else None)
    backend = _wheel(staging, f"{name}_backend", {
        f"{name}_backend/apps/{path.relative_to(source).as_posix()}": path.read_text()
        for path in source.rglob("*") if path.is_file()})
    browser = build_browser_wheel(backend, Path(staging) / "browser",
                                  namespace=f"{name}_ui", entrypoint="client:mount")
    dependencies = ()
    if profile == "system":  # The system app ships a data driver as a dependency.
        dependencies = (_wheel(staging, "demo_data_driver", {
            f"demo_data_driver/{path.name}": path.read_text()
            for path in (DRIVER_SOURCE / "demo_data_driver").glob("*.py")}),)
    return backend, browser, dependencies


@base.get("/healthz")
async def health():
    return {"ok": True}


@base.get("/demo/status")
async def status():
    from pytincture.backend.sandbox import landlock_abi
    return {"mode": MODE, "landlock_abi": landlock_abi(), "kernel": platform.release(),
            "machine": platform.machine()}


@base.post("/demo/install")
async def install(request: Request, profile: str = "standard"):
    # Stand-in for a platform's trusted control plane: loopback callers only.
    if request.client is None or request.client.host != "127.0.0.1":
        raise HTTPException(status_code=404)
    if profile not in PROFILES:
        raise HTTPException(status_code=400, detail="profile must be standard, system or overgrant")
    if profile == "overgrant" and not SANDBOX:
        raise HTTPException(status_code=400, detail="grants need DEMO_SANDBOX=on")
    policy = SYSTEM_POLICY if profile in {"system", "overgrant"} and SANDBOX else None
    staging = tempfile.mkdtemp(prefix="sandbox-probe-")
    try:
        backend, browser, dependencies = _build_artifacts(staging, profile)
        try:
            release = await manager.install(PROFILES[profile][0], backend, browser,
                                            approval_id="local-demo", sandbox_policy=policy,
                                            dependencies=dependencies)
        except ValueError as error:
            raise HTTPException(status_code=400, detail=str(error)) from None
    finally:
        shutil.rmtree(staging, ignore_errors=True)
    return {"app": PROFILES[profile][0], "release": release["release"], "mode": MODE,
            "grants": policy.to_dict() if policy else None}


@base.get("/")
async def shell():
    mode = {"on": "on", "off": "off", "isolated": "off, isolated process"}[MODE]
    return HTMLResponse(f'''<!doctype html><html><head><meta charset="utf-8">
<title>Microapp sandbox demo</title><style>
body{{font:15px system-ui,sans-serif;margin:24px;max-width:1100px}}
table{{border-collapse:collapse;margin-top:12px}} td,th{{border:1px solid #ccc;padding:4px 8px;text-align:left;vertical-align:top}}
tr.ok td:nth-child(3){{color:#126b2f;font-weight:600}} tr.bad td:nth-child(3){{color:#b00020;font-weight:700}}
code{{font-size:12px;word-break:break-all}} button{{margin:4px 8px 4px 0;padding:6px 12px}}
</style></head><body>
<h1>Microapp sandbox demo (sandbox {mode})</h1>
<p id="kernel"></p><p id="status">Starting the platform</p><nav id="apps"></nav><main id="microapp"></main>
<script src="/frontend/pyodide/0.29.3/full/pyodide.js"></script>
<script type="module">
import {{MicroappClient}} from '/frontend/microapps.js';
fetch('/demo/status').then(r => r.json()).then(s => document.getElementById('kernel').textContent =
  `Kernel ${{s.kernel}} (${{s.machine}}), Landlock ABI ${{s.landlock_abi || 'unavailable'}}`);
window.runtime = await loadPyodide({{indexURL: '/frontend/pyodide/0.29.3/full/'}});
window.client = new MicroappClient({{runtime, pollMs: 1000,
  onCatalog: catalog => {{
    if (catalog.apps.length) document.getElementById('status').textContent = 'Microapp installed.';
    for (const app of catalog.apps) {{
      if (document.getElementById('open-' + app.id)) continue;
      const button = document.createElement('button'); button.id = 'open-' + app.id;
      button.textContent = 'Open ' + app.id;
      button.onclick = () => client.mount(app.id, document.getElementById('microapp')).catch(e => window.failure = String(e));
      document.getElementById('apps').append(button);
    }}
  }}, onError: e => window.failure = String(e)}});
await client.start();
document.getElementById('status').textContent = 'Platform ready. Waiting for a microapp install.';
</script></body></html>''')


# Demo stand-in for the platform's own permission service: what the signed-in
# user may do in each app. Real platforms look this up from their session.
DEMO_PERMISSIONS = {"sandbox-probe": {"roles": ["viewer"], "features": []},
                    "system-probe": {"roles": ["admin"], "features": ["reports", "export"]}}

# Demo only: every browser may use the catalog. A platform checks its own session here.
app = create_microapp_host(base, manager, authorize=lambda scope, app_id: True,
                           permissions=lambda scope, app_id: DEMO_PERMISSIONS.get(app_id))

if __name__ == "__main__":
    uvicorn.run(app, host="0.0.0.0", port=8000, log_level="info")
