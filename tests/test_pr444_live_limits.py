import asyncio

import httpx

from pytincture import PytinctureConfig, create_app
from pytincture.microapps import LiveMicroappManager, create_microapp_host
from pytincture.packaged_apps import build_app_manifest
from test_live_microapps import artifacts, wheel


def test_live_microapp_enforces_lower_limits(tmp_path):
    _, browser = artifacts(tmp_path)
    root = tmp_path / "source-0.1.0"
    (root / "services.py").write_text("""
import time
from pytincture.dataclass import backend_for_frontend, bff_limits

def burn():
    deadline = time.process_time() + 2
    while time.process_time() < deadline:
        pass
    return "done"

@backend_for_frontend
class Data:
    def __init__(self, _user): pass
    def read(self): return burn()

    @bff_limits(isolated_cpu_seconds=1)
    def cpu(self): return burn()

    @bff_limits(call_timeout_seconds=1)
    def wait(self):
        time.sleep(2)
        return "done"

    @bff_limits(result_max_bytes=64)
    def large(self): return "x" * 128
""")
    build_app_manifest(root, "orders")
    backend = wheel(tmp_path, "demo_backend", "0.1.0", {
        "demo_backend/apps/" + path.name: path.read_text() for path in root.iterdir()
    })

    async def exercise():
        config = PytinctureConfig(
            modules_path=str(tmp_path), bff_execution_mode="isolated-process",
            bff_isolated_cpu_seconds=5, bff_call_timeout_seconds=15,
            bff_result_max_bytes=1024,
        )
        manager = LiveMicroappManager(tmp_path / "store", config)
        host = create_microapp_host(create_app(config), manager, authorize=lambda scope, app: True)
        await manager.start()
        try:
            await manager.install("orders", backend, browser, approval_id="review")
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=host), base_url="http://127.0.0.1"
            ) as client:
                item = (await client.get("/_microapps/catalog")).json()["apps"][0]
                url = item["bff_base"] + "/classcall/services.py/Data/"
                for method, status, limit, value in [
                    ("read", 200, None, None),
                    ("cpu", 504, "BFF_ISOLATED_CPU_SECONDS", "1"),
                    ("wait", 504, "BFF_CALL_TIMEOUT_SECONDS", "1"),
                    ("large", 413, "BFF_RESULT_MAX_BYTES", "64"),
                ]:
                    response = await client.post(url + method, json={"args": [], "kwargs": {}})
                    print(method, response.status_code, response.text)
                    assert response.status_code == status, response.text
                    assert response.headers.get("x-pytincture-limit") == limit
                    reported_value = response.headers.get("x-pytincture-limit-value")
                    if value is None:
                        assert reported_value is None
                    else:
                        assert reported_value is not None
                        assert float(reported_value) == float(value)
                    if method == "read":
                        assert response.json() == "done"
        finally:
            await manager.close()

    asyncio.run(exercise())
