"""Loopback-only browser acceptance fixture; never deploy this server."""
import os
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from fastapi import FastAPI
from fastapi.responses import HTMLResponse
from fastapi.staticfiles import StaticFiles
import uvicorn
from pytincture import PytinctureConfig
from pytincture.microapps import LiveMicroappManager, create_microapp_host
from pytincture.backend.sandbox import landlock_abi
from test_live_microapps import artifacts, stream_artifacts

root = Path(tempfile.mkdtemp(prefix="pytincture-live-e2e-")).resolve()
backend, browser = artifacts(root)
manager = LiveMicroappManager(root / "store", PytinctureConfig(modules_path=str(root)), sandbox=False)
# Streams run in sandboxed children. With no Landlock the install fails, so
# the browser test fails instead of skipping; the ABI is logged either way.
LANDLOCK_ABI = landlock_abi()
print(f"live microapp fixture: Landlock ABI {LANDLOCK_ABI}", flush=True)
# Call scratch folders are private, so the gate files live in a folder the
# stream release declares and the platform grants.
stream_scratch = root / "stream-gates"
stream_scratch.mkdir()
stream_backend, stream_browser = stream_artifacts(
    root, sandbox={"write_paths": [str(stream_scratch)]})
sandboxed = LiveMicroappManager(root / "sandboxed", PytinctureConfig(modules_path=str(root)),
                                prefix="/_sandboxed", sandbox=True)
base = FastAPI()
base.mount("/frontend", StaticFiles(directory=Path(__file__).resolve().parents[1] / "pytincture/frontend"))


@base.get("/healthz")
async def health():
    return {"ok": True}


@base.post("/test-only-install")
async def install():
    return await manager.install("orders", backend, browser, approval_id="test-review")


@base.post("/test-only-install-stream")
async def install_stream():
    return await sandboxed.install("feed", stream_backend, stream_browser, approval_id="test-review",
                                   sandbox_policy={"write_paths": [str(stream_scratch)]})


@base.get("/test-only-stream-state")
async def stream_state():
    """The gate files and which children that wrote a pid are still running."""
    def alive(pid):
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return False
        return True
    pids_file = stream_scratch / "pids"
    pids = [int(line) for line in pids_file.read_text().split()] if pids_file.exists() else []
    return {"landlock_abi": LANDLOCK_ABI, "waiting": (stream_scratch / "waiting").exists(),
            "go": (stream_scratch / "go").exists(), "children": pids,
            "running": [pid for pid in pids if alive(pid)]}


@base.post("/test-only-stream-go")
async def stream_go():
    (stream_scratch / "go").touch()
    return {"ok": True}


@base.post("/test-only-stream-reset")
async def stream_reset():
    for name in ("go", "waiting"):
        (stream_scratch / name).unlink(missing_ok=True)
    return {"ok": True}


def page(catalog_url):
    return HTMLResponse('''<!doctype html><html><body>
<div id="status">Starting platform</div><nav id="apps"></nav><main id="microapp"></main>
<script src="/frontend/pyodide/0.29.3/full/pyodide.js"></script>
<script type="module">
import {MicroappClient} from '/frontend/microapps.js';
window.runtime = await loadPyodide({indexURL: '/frontend/pyodide/0.29.3/full/'});
await runtime.runPythonAsync("platform_startup_marker = 'original bundle still running'");
window.client = new MicroappClient({runtime, pollMs: 1000, catalogUrl: 'CATALOG_URL',
  onCatalog: catalog => {
    for (const app of catalog.apps) {
      if (document.getElementById('open-' + app.id)) continue;
      const button = document.createElement('button'); button.id = 'open-' + app.id;
      button.textContent = 'Open ' + app.id;
      button.onclick = () => client.mount(app.id, document.getElementById('microapp')).catch(e => window.failure = String(e));
      document.getElementById('apps').append(button);
    }
  }, onError: e => window.failure = String(e)});
await client.start();
document.getElementById('status').textContent = 'Platform ready';
</script></body></html>'''.replace('CATALOG_URL', catalog_url))


@base.get("/")
async def shell():
    return page("/_microapps/catalog")


@base.get("/sandboxed")
async def sandboxed_shell():
    return page("/_sandboxed/catalog")


app = create_microapp_host(
    create_microapp_host(base, manager, authorize=lambda scope, app_id: True),
    sandboxed, authorize=lambda scope, app_id: True)
if __name__ == "__main__":
    uvicorn.run(app, host="127.0.0.1", port=41839, log_level="warning")
