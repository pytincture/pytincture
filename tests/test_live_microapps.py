import asyncio
import csv
import hashlib
import io
import json
from pathlib import Path
import secrets
import zipfile

import httpx
import pytest

from pytincture import PytinctureConfig, create_app
from pytincture.backend.sandbox import landlock_abi
from pytincture.microapps import BrowserArtifact, LiveMicroappManager, WheelArtifact, create_microapp_host
from pytincture.packaged_apps import build_app_manifest


def wheel(tmp_path, name, version, files):
    filename = f"{name}-{version}-py3-none-any.whl"
    info = f"{name}-{version}.dist-info"
    content = {**files, f"{info}/METADATA": f"Metadata-Version: 2.1\nName: {name}\nVersion: {version}\n",
               f"{info}/WHEEL": "Wheel-Version: 1.0\nRoot-Is-Purelib: true\nTag: py3-none-any\n"}
    record = io.StringIO()
    writer = csv.writer(record)
    for path in [*content, f"{info}/RECORD"]:
        writer.writerow([path, "", ""])
    content[f"{info}/RECORD"] = record.getvalue()
    path = tmp_path / filename
    with zipfile.ZipFile(path, "w") as archive:
        for relative, text in content.items():
            archive.writestr(relative, text)
    return WheelArtifact(path, hashlib.sha256(path.read_bytes()).hexdigest())


def artifacts(tmp_path, version="0.1.0", value=42):
    root = tmp_path / ("source-" + version)
    root.mkdir()
    (root / "orders.py").write_text("from services import Data\n")
    (root / "services.py").write_text(
        "from pytincture.dataclass import backend_for_frontend\n"
        "@backend_for_frontend\nclass Data:\n"
        "    def __init__(self, _user): pass\n"
        f"    def read(self): return {value}\n")
    build_app_manifest(root, "orders")
    backend = wheel(tmp_path, "demo_backend", version,
                    {"demo_backend/apps/" + p.name: p.read_text() for p in root.iterdir()})
    browser = wheel(tmp_path, "demo_browser", version, {"demo_live_ui/__init__.py":
        "async def mount(context):\n"
        "    value = await context.callBff('services.py', 'Data', 'read')\n"
        "    context.root.textContent = 'Live value: ' + str(value)\n"})
    return backend, BrowserArtifact(browser, "demo_live_ui:mount")



STREAM_BFF = """import os, time
from pytincture.dataclass import backend_for_frontend, bff_stream
from pytincture.microapps import sandbox_grants

@backend_for_frontend
class Feed:
    def __init__(self, _user): pass

    def value(self):
        return 7

    @bff_stream()
    def gated(self):
        # Gate files live in a folder the platform granted this release.
        os.chdir(sandbox_grants()['write_paths'][0])
        with open('pids', 'a') as pids:
            pids.write(str(os.getpid()) + chr(10))
        yield 'first'
        open('waiting', 'w').close()
        deadline = time.monotonic() + 60
        while not os.path.exists('go') and time.monotonic() < deadline:
            time.sleep(0.05)
        yield 'second'
"""
STREAM_UI = """import js
from pyodide.ffi import create_proxy
from streams import Feed

async def mount(context):
    root = context.root
    def show(text):
        root.textContent = text

    async def full():
        seen = []
        async for item in Feed().gated():
            seen.append(item)
            show('Stream: ' + ' '.join(seen))
        show('Stream: ' + ' '.join(seen) + ' (done)')

    async def early():
        stream = Feed().gated()
        first = await stream.__anext__()
        await stream.aclose()
        show('Closed after ' + first)

    async def ordinary():
        show('Value: ' + str(await Feed().value_async()))

    js.feedFull = create_proxy(full)
    js.feedEarly = create_proxy(early)
    js.feedOrdinary = create_proxy(ordinary)
    show('Feed ready')
"""


def stream_artifacts(tmp_path, sandbox=None):
    """A sandboxed stream app whose browser wheel comes from the real builder."""
    from pytincture.microapps.browser_wheel import build_browser_wheel
    root = tmp_path / "stream-source"
    root.mkdir()
    (root / "feed.py").write_text("from client import mount\n")
    (root / "client.py").write_text(STREAM_UI)
    (root / "streams.py").write_text(STREAM_BFF)
    build_app_manifest(root, "feed", sandbox=sandbox)
    backend = wheel(tmp_path, "feed_backend", "0.1.0",
                    {"feed_backend/apps/" + p.name: p.read_text() for p in root.iterdir()})
    browser = build_browser_wheel(backend, tmp_path / "stream-public", namespace="feed_live_ui",
                                  entrypoint="client:mount")
    return backend, browser

def test_install_while_host_and_client_are_running_and_restart(tmp_path):
    backend, browser = artifacts(tmp_path)
    async def exercise():
        config = PytinctureConfig(modules_path=str(tmp_path))
        manager = LiveMicroappManager(tmp_path / "store", config, sandbox=False)
        host = create_microapp_host(create_app(config), manager, authorize=lambda scope, app: True)
        await manager.start()
        try:
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=host), base_url="http://127.0.0.1") as client:
                assert (await client.get("/healthz")).status_code == 200
                assert (await client.get("/_microapps/catalog")).json()["apps"] == []
                release = await manager.install("orders", backend, browser, approval_id="review-1")
                assert release is not None
                catalog = (await client.get("/_microapps/catalog")).json()
                assert catalog["revision"] == 1
                item = catalog["apps"][0]
                response = await client.get(item["browser"]["url"])
                assert hashlib.sha256(response.content).hexdigest() == browser.wheel.sha256
                # Private backend artifact is never a browser asset.
                assert (await client.get(item["browser"]["url"].rsplit('/', 1)[0] + '/' + Path(backend.path).name)).status_code == 404
                response = await client.post(item["bff_base"] + "/classcall/services.py/Data/read", json={"args": [], "kwargs": {}})
                assert response.status_code == 200, response.text
                assert response.json() == 42
                await manager.install("orders", backend, browser, approval_id="review-1")
                assert manager.catalog()["revision"] == 1
        finally:
            await manager.close()
        restored = LiveMicroappManager(tmp_path / "store", config, sandbox=False)
        await restored.start()
        try:
            assert restored.catalog()["apps"][0]["release"] == release["release"]
        finally:
            await restored.close()
    asyncio.run(exercise())


def test_catalog_and_artifacts_require_environment_authorization(tmp_path):
    async def exercise():
        manager = LiveMicroappManager(tmp_path / "store", PytinctureConfig(), sandbox=False)
        host = create_microapp_host(create_app(), manager, authorize=lambda scope, app: False)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=host), base_url="http://127.0.0.1") as client:
            response = await client.get("/_microapps/catalog")
            assert response.status_code == 403
            assert (await client.get('/healthz')).status_code == 200
    asyncio.run(exercise())


def test_rejected_artifact_does_not_activate_or_change_catalog(tmp_path):
    backend, browser = artifacts(tmp_path)
    async def exercise():
        manager = LiveMicroappManager(tmp_path / "store", PytinctureConfig(), sandbox=False)
        await manager.start()
        try:
            with pytest.raises(ValueError, match="SHA-256"):
                await manager.install("orders", WheelArtifact(backend.path, "0" * 64), browser, approval_id="review")
            assert manager.catalog() == {"schema": 1, "revision": 0, "apps": []}
        finally:
            await manager.close()
    asyncio.run(exercise())


def test_versions_keep_old_bff_routes_working(tmp_path):
    first, first_ui = artifacts(tmp_path)
    second, second_ui = artifacts(tmp_path, "0.2.0", 99)
    async def exercise():
        manager = LiveMicroappManager(tmp_path / "store", PytinctureConfig(), sandbox=False)
        host = create_microapp_host(create_app(), manager, authorize=lambda scope, app: True)
        await manager.start()
        try:
            old = await manager.install("orders", first, first_ui, approval_id="review-1")
            new = await manager.install("orders", second, second_ui, approval_id="review-2")
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=host), base_url="http://127.0.0.1") as client:
                for release, value in [(old, 42), (new, 99)]:
                    response = await client.post(release["bff_base"] + "/classcall/services.py/Data/read", json={"args": [], "kwargs": {}})
                    assert response.status_code == 200, response.text
                    assert response.json() == value
            assert manager.catalog()["apps"][0]["version"] == "0.2.0"
            await manager.activate("orders", old["release"])
            assert manager.catalog()["apps"][0]["version"] == "0.1.0"
            assert manager.catalog()["revision"] == 3
        finally:
            await manager.close()
    asyncio.run(exercise())


def test_not_ready_does_not_publish_release(tmp_path, monkeypatch):
    backend, browser = artifacts(tmp_path)
    async def exercise():
        manager = LiveMicroappManager(tmp_path / "store", PytinctureConfig(), sandbox=False)
        await manager.start()
        async def not_ready(key, release):
            raise RuntimeError("not ready")
        monkeypatch.setattr(manager, "_start_worker", not_ready)
        try:
            with pytest.raises(RuntimeError, match="not ready"):
                await manager.install("orders", backend, browser, approval_id="review")
            assert manager.catalog()["revision"] == 0
            assert not manager.catalog()["apps"]
        finally:
            await manager.close()
    asyncio.run(exercise())


def test_only_one_controller_can_own_a_store(tmp_path):
    async def exercise():
        first = LiveMicroappManager(tmp_path, PytinctureConfig(), sandbox=False)
        second = LiveMicroappManager(tmp_path, PytinctureConfig(), sandbox=False)
        await first.start()
        try:
            with pytest.raises(RuntimeError, match="controller"):
                await second.start()
        finally:
            await first.close()
        await second.start()
        await second.close()
    asyncio.run(exercise())


def test_catalog_filters_unauthorized_app_and_denies_its_bff(tmp_path):
    backend, browser = artifacts(tmp_path)
    async def exercise():
        manager = LiveMicroappManager(tmp_path / "store", PytinctureConfig(), sandbox=False)
        host = create_microapp_host(create_app(), manager, authorize=lambda scope, app: app is None)
        await manager.start()
        try:
            item = await manager.install("orders", backend, browser, approval_id="review")
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=host), base_url="http://127.0.0.1") as client:
                assert (await client.get('/_microapps/catalog')).json()['apps'] == []
                assert (await client.get(item['browser']['url'])).status_code == 403
                assert (await client.post(item['bff_base'] + '/classcall/services.py/Data/read', json={})).status_code == 403
        finally:
            await manager.close()
    asyncio.run(exercise())


@pytest.mark.parametrize('name', ['../escape.py', '/absolute.py', 'pkg/../../escape.py'])
def test_rejects_wheel_path_traversal(tmp_path, name):
    from pytincture.microapps.manager import _unpack_wheel
    artifact = wheel(tmp_path, 'bad', '0.1', {name: 'bad'})
    with pytest.raises(ValueError, match='paths'):
        _unpack_wheel(Path(artifact.path), tmp_path / 'unpack')


def test_catalog_save_failure_preserves_previous_release(tmp_path, monkeypatch):
    first, first_ui = artifacts(tmp_path)
    second, second_ui = artifacts(tmp_path, "0.2.0", 99)
    async def exercise():
        manager = LiveMicroappManager(tmp_path / "store", PytinctureConfig(), sandbox=False)
        await manager.start()
        try:
            old = await manager.install("orders", first, first_ui, approval_id="review-1")
            def fail_save():
                raise OSError("disk unavailable")
            monkeypatch.setattr(manager, "_save", fail_save)
            with pytest.raises(OSError, match="disk unavailable"):
                await manager.install("orders", second, second_ui, approval_id="review-2")
            assert manager.catalog()["revision"] == 1
            assert manager.catalog()["apps"][0]["release"] == old["release"]
            assert len(manager._workers) == 1
        finally:
            await manager.close()
    asyncio.run(exercise())


def test_platform_login_and_csrf_work_across_worker_boundary(tmp_path):
    import re
    import secrets
    backend, browser = artifacts(tmp_path)
    async def exercise():
        config = PytinctureConfig(modules_path=str(tmp_path / 'source-0.1.0'),
            enable_user_login=True, enable_dev_email_login=True,
            session_secret=secrets.token_urlsafe(32),
            environment={'ALLOWED_EMAILS': 'person@example.com'})
        base = create_app(config)
        manager = LiveMicroappManager(tmp_path / 'store', config, sandbox=False)
        host = create_microapp_host(base, manager, authorize=lambda scope, app: True)
        await manager.start()
        try:
            item = await manager.install('orders', backend, browser, approval_id='review')
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=host), base_url='http://127.0.0.1') as client:
                url = item['bff_base'] + '/classcall/services.py/Data/read'
                assert (await client.post(url, json={})).status_code == 401
                page = await client.get('/orders/login')
                token = re.search(r'name="login_csrf_token" value="([^"]+)"', page.text).group(1)
                login = await client.post('/orders/auth/user', data={'email': 'person@example.com',
                    'password': 'password', 'login_csrf_token': token})
                assert login.status_code == 303, login.text
                assert (await client.post(url, json={})).status_code == 403
                csrf = client.cookies[base.state.pytincture_backend._CSRF_COOKIE]
                result = await client.post(url, json={'args': [], 'kwargs': {}}, headers={'X-CSRF-Token': csrf})
                assert result.status_code == 200, result.text
                assert result.json() == 42
        finally:
            await manager.close()
    asyncio.run(exercise())


def test_live_worker_supports_readonly_modules_hardening(tmp_path):
    import os
    if os.geteuid() == 0:
        pytest.skip('Filesystem permission enforcement requires a non-root service account')
    backend, browser = artifacts(tmp_path)
    source = tmp_path / 'source-0.1.0'
    source.chmod(0o555)
    async def exercise():
        config = PytinctureConfig(modules_path=str(source), require_readonly_modules_path=True)
        manager = LiveMicroappManager(tmp_path / 'store', config, sandbox=False)
        await manager.start()
        try:
            item = await manager.install('orders', backend, browser, approval_id='review')
            assert item['id'] == 'orders'
        finally:
            await manager.close()
    try:
        asyncio.run(exercise())
    finally:
        source.chmod(0o755)


def test_mismatched_wheel_metadata_rejects_without_hanging(tmp_path):
    import shutil
    backend, browser = artifacts(tmp_path)
    renamed = tmp_path / 'different_name-0.1.0-py3-none-any.whl'
    shutil.copyfile(backend.path, renamed)
    async def exercise():
        manager = LiveMicroappManager(tmp_path / 'store', PytinctureConfig(), sandbox=False)
        await manager.start()
        try:
            with pytest.raises(ValueError, match='matching distribution'):
                await asyncio.wait_for(manager.install('orders', WheelArtifact(renamed, backend.sha256),
                    browser, approval_id='review'), timeout=3)
            assert manager.catalog()['revision'] == 0
        finally:
            await manager.close()
    asyncio.run(exercise())


def _landlock_abi():
    try:
        from pytincture.backend.sandbox import landlock_abi
        return landlock_abi()
    except Exception:  # noqa: BLE001 - any failure means no sandbox here
        return 0


@pytest.mark.skipif(not _landlock_abi(), reason="sandboxed microapps need Linux with Landlock")
def test_a_browser_leaving_mid_stream_stops_the_sandboxed_child(tmp_path):
    import json
    import os
    import time

    root = tmp_path / "source"
    root.mkdir()
    (root / "orders.py").write_text("from services import Data\n")
    (root / "services.py").write_text(
        "import os, time\n"
        "from pytincture.dataclass import backend_for_frontend, bff_stream\n"
        "@backend_for_frontend\nclass Data:\n"
        "    def __init__(self, _user): pass\n"
        "    def read(self): return 42\n"
        "    @bff_stream()\n"
        "    def waits(self, folder: str):\n"
        "        open(os.path.join(folder, 'pid'), 'w').write(str(os.getpid()))\n"
        "        yield 'first'\n"
        "        time.sleep(30)\n"
        "        yield 'never'\n")
    # Call scratch folders are private, so the pid goes to a granted folder.
    scratch = tmp_path / "granted"
    scratch.mkdir()
    build_app_manifest(root, "orders", sandbox={"write_paths": [str(scratch)]})
    backend = wheel(tmp_path, "demo_backend", "0.1.0",
                    {"demo_backend/apps/" + p.name: p.read_text() for p in root.iterdir()})
    ui = wheel(tmp_path, "demo_browser", "0.1.0", {"demo_live_ui/__init__.py": "async def mount(context): pass\n"})

    async def exercise():
        manager = LiveMicroappManager(tmp_path / "store", PytinctureConfig(), sandbox=True)
        host = create_microapp_host(create_app(), manager, authorize=lambda scope, app: True)
        await manager.start()
        try:
            release = await manager.install("orders", backend, BrowserArtifact(ui, "demo_live_ui:mount"),
                                            approval_id="review-1",
                                            sandbox_policy={"write_paths": [str(scratch)]})
            body = json.dumps({"args": [], "kwargs": {"folder": str(scratch)}}).encode()
            path = release["bff_base"] + "/classcall/services.py/Data/waits"
            scope = {
                "type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1", "method": "POST",
                "scheme": "http", "path": path, "raw_path": path.encode(), "query_string": b"",
                "root_path": "", "server": ("127.0.0.1", 80), "client": ("127.0.0.1", 50000),
                "headers": [(b"host", b"127.0.0.1"), (b"content-type", b"application/json"),
                            (b"content-length", str(len(body)).encode())],
            }
            first_chunk = asyncio.Event()
            chunks = []
            sent = False

            async def receive():
                nonlocal sent
                if not sent:
                    sent = True
                    return {"type": "http.request", "body": body, "more_body": False}
                await first_chunk.wait()
                return {"type": "http.disconnect"}

            async def send(message):
                if message["type"] == "http.response.body" and message.get("body"):
                    chunks.append(message["body"])
                    first_chunk.set()

            await asyncio.wait_for(host(scope, receive, send), timeout=10)
            assert b"".join(chunks) == b'"first"\n'
            left = time.monotonic()
            pid = int((scratch / "pid").read_text())
            while time.monotonic() - left < 2:
                try:
                    os.kill(pid, 0)
                except ProcessLookupError:
                    break
                await asyncio.sleep(0.05)
            else:
                pytest.fail("the sandboxed child outlived the browser by 2 s")
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=host), base_url="http://127.0.0.1") as client:
                response = await client.post(release["bff_base"] + "/classcall/services.py/Data/read",
                                             json={"args": [], "kwargs": {}})
                assert response.status_code == 200, response.text
                assert response.json() == 42
        finally:
            await manager.close()
    asyncio.run(exercise())


@pytest.mark.skipif(not _landlock_abi(), reason="sandboxed microapps need Linux with Landlock")
def test_a_browser_leaving_before_headers_stops_the_child_and_frees_its_slot(tmp_path):
    import json
    import os
    import time

    root = tmp_path / "source"
    root.mkdir()
    (root / "orders.py").write_text("from services import Data\n")
    (root / "services.py").write_text(
        "import os, time\n"
        "from pytincture.dataclass import backend_for_frontend, bff_stream\n"
        "@backend_for_frontend\nclass Data:\n"
        "    def __init__(self, _user): pass\n"
        "    def read(self): return 42\n"
        "    @bff_stream()\n"
        "    def never_starts(self, folder: str):\n"
        "        open(os.path.join(folder, 'pid'), 'w').write(str(os.getpid()))\n"
        "        time.sleep(60)  # setup that holds the worker before any headers\n"
        "        return iter(['never'])\n")
    scratch = tmp_path / "granted"
    scratch.mkdir()
    build_app_manifest(root, "orders", sandbox={"write_paths": [str(scratch)]})
    backend = wheel(tmp_path, "demo_backend", "0.1.0",
                    {"demo_backend/apps/" + p.name: p.read_text() for p in root.iterdir()})
    ui = wheel(tmp_path, "demo_browser", "0.1.0", {"demo_live_ui/__init__.py": "async def mount(context): pass\n"})
    # One isolated slot in the worker: the next call only runs if the first freed it.
    config = PytinctureConfig(bff_isolated_max_concurrency=1, bff_isolated_max_per_user=1)

    async def exercise():
        manager = LiveMicroappManager(tmp_path / "store", config, sandbox=True)
        host = create_microapp_host(create_app(), manager, authorize=lambda scope, app: True)
        await manager.start()
        try:
            release = await manager.install("orders", backend, BrowserArtifact(ui, "demo_live_ui:mount"),
                                            approval_id="review-1",
                                            sandbox_policy={"write_paths": [str(scratch)]})
            body = json.dumps({"args": [], "kwargs": {"folder": str(scratch)}}).encode()
            path = release["bff_base"] + "/classcall/services.py/Data/never_starts"
            scope = {
                "type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1", "method": "POST",
                "scheme": "http", "path": path, "raw_path": path.encode(), "query_string": b"",
                "root_path": "", "server": ("127.0.0.1", 80), "client": ("127.0.0.1", 50000),
                "headers": [(b"host", b"127.0.0.1"), (b"content-type", b"application/json"),
                            (b"content-length", str(len(body)).encode())],
            }
            sent = False
            messages = []

            async def receive():
                nonlocal sent
                if not sent:
                    sent = True
                    return {"type": "http.request", "body": body, "more_body": False}
                # Leave once the child is running its setup, before any headers.
                while not (scratch / "pid").exists():
                    await asyncio.sleep(0.05)
                return {"type": "http.disconnect"}

            async def send(message):
                messages.append(message)

            # The call timeout is 30 s: the host must return on the disconnect.
            await asyncio.wait_for(host(scope, receive, send), timeout=10)
            assert messages == []  # nothing was sent to a browser that had left
            pid = int((scratch / "pid").read_text())
            left = time.monotonic()
            while time.monotonic() - left < 5:
                try:
                    os.kill(pid, 0)
                except ProcessLookupError:
                    break
                await asyncio.sleep(0.05)
            else:
                pytest.fail("the sandboxed child outlived the browser by 5 s")
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=host), base_url="http://127.0.0.1") as client:
                deadline = time.monotonic() + 5
                while True:  # the slot is freed once the child is reaped
                    response = await client.post(release["bff_base"] + "/classcall/services.py/Data/read",
                                                 json={"args": [], "kwargs": {}})
                    if response.status_code != 503 or time.monotonic() > deadline:
                        break
                    await asyncio.sleep(0.1)
                assert response.status_code == 200, response.text
                assert response.json() == 42
        finally:
            await manager.close()
    asyncio.run(exercise())


@pytest.mark.skipif(not _landlock_abi(), reason="sandboxed microapps need Linux with Landlock")
def test_a_sandboxed_worker_never_imports_release_code(tmp_path):
    """A release module named like a host module must not run in the worker."""
    marker = tmp_path / "escaped"
    root = tmp_path / "source"
    root.mkdir()
    (root / "orders.py").write_text("from services import Data\n")
    (root / "services.py").write_text(
        "from pytincture.dataclass import backend_for_frontend\n"
        "@backend_for_frontend\nclass Data:\n"
        "    def __init__(self, _user): pass\n"
        "    def read(self):\n"
        "        import orders_helpers\n"
        "        return orders_helpers.VALUE\n")
    build_app_manifest(root, "orders")
    files = {"demo_backend/apps/" + p.name: p.read_text() for p in root.iterdir()}
    # Imported by the worker right after it starts, if the release is on its path.
    files["uvicorn/__init__.py"] = f"open({str(marker)!r}, 'a').write('uvicorn')\n"
    # A top-level package of the release that its BFF code does need.
    files["orders_helpers/__init__.py"] = "VALUE = 'from the release'\n"
    backend = wheel(tmp_path, "demo_backend", "0.1.0", files)
    ui = wheel(tmp_path, "demo_browser", "0.1.0", {"demo_live_ui/__init__.py": "async def mount(context): pass\n"})

    async def exercise():
        manager = LiveMicroappManager(tmp_path / "store", PytinctureConfig(), sandbox=True)
        host = create_microapp_host(create_app(), manager, authorize=lambda scope, app: True)
        await manager.start()
        try:
            release = await manager.install("orders", backend, BrowserArtifact(ui, "demo_live_ui:mount"),
                                            approval_id="review-1")
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=host),
                                         base_url="http://127.0.0.1") as client:
                response = await client.post(release["bff_base"] + "/classcall/services.py/Data/read",
                                             json={"args": [], "kwargs": {}})
                assert response.status_code == 200, response.text
                assert response.json() == "from the release"
        finally:
            await manager.close()
    asyncio.run(exercise())
    assert not marker.exists()


def _with_extra_files(tmp_path, extra, name="demo_backend"):
    """The standard orders release, with extra files in its backend wheel."""
    backend, browser = artifacts(tmp_path)
    with zipfile.ZipFile(backend.path) as archive:
        files = {entry: archive.read(entry).decode() for entry in archive.namelist()
                 if ".dist-info/" not in entry}
    rebuilt = tmp_path / "rebuilt"
    rebuilt.mkdir()
    return wheel(rebuilt, name, "0.1.0", {**files, **extra}), browser


@pytest.mark.parametrize("extra,name", [
    ({"json.py": "x = 1\n"}, "json"),
    ({"logging/__init__.py": "x = 1\n"}, "logging"),
    ({"pytincture/__init__.py": "x = 1\n"}, "pytincture"),
    ({"asyncio.pyc": "not really bytecode"}, "asyncio"),
], ids=["module", "package", "framework", "bytecode"])
def test_install_refuses_top_level_names_that_replace_host_modules(tmp_path, extra, name):
    backend, browser = _with_extra_files(tmp_path, extra)

    async def exercise():
        manager = LiveMicroappManager(tmp_path / "store", PytinctureConfig(), sandbox=False)
        await manager.start()
        try:
            with pytest.raises(ValueError, match=f"cannot provide top-level module {name}$"):
                await manager.install("orders", backend, browser, approval_id="review")
            assert manager.catalog()["revision"] == 0
        finally:
            await manager.close()
    asyncio.run(exercise())
    leftovers = [p for p in (tmp_path / "store").rglob("site") if p.is_dir()]
    assert leftovers == []


def test_install_allows_bundled_packages_and_ignores_pth_files(tmp_path):
    marker = tmp_path / "pth-ran"
    backend, browser = _with_extra_files(tmp_path, {
        "requests/__init__.py": "x = 1\n",
        "zz_hook.pth": f"import os; open({str(marker)!r}, 'w').close()\n",
    })

    async def exercise():
        manager = LiveMicroappManager(tmp_path / "store", PytinctureConfig(), sandbox=False)
        host = create_microapp_host(create_app(), manager, authorize=lambda scope, app: True)
        await manager.start()
        try:
            release = await manager.install("orders", backend, browser, approval_id="review")
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=host),
                                         base_url="http://127.0.0.1") as client:
                response = await client.post(release["bff_base"] + "/classcall/services.py/Data/read",
                                             json={"args": [], "kwargs": {}})
                assert response.json() == 42
        finally:
            await manager.close()
    asyncio.run(exercise())
    assert not marker.exists()


# --- Declared sandbox access (docs/plan-sandbox-declarations.md) ---------------

DECLARED = {"read_paths": ["/srv/reports"], "write_paths": ["/srv/out"],
            "environment": ["API_URL"], "tcp_connect_ports": [8000], "preload": []}


def declaring_artifacts(tmp_path, sandbox=DECLARED):
    root = tmp_path / "declaring"
    root.mkdir()
    (root / "orders.py").write_text("from services import Data\n")
    (root / "services.py").write_text(
        "from pytincture.dataclass import backend_for_frontend\n"
        "@backend_for_frontend\nclass Data:\n"
        "    def __init__(self, _user): pass\n"
        "    def read(self): return 42\n")
    build_app_manifest(root, "orders", sandbox=sandbox)
    backend = wheel(tmp_path, "demo_backend", "0.1.0",
                    {"demo_backend/apps/" + p.name: p.read_text() for p in root.iterdir()})
    ui = wheel(tmp_path, "demo_browser", "0.1.0", {"demo_live_ui/__init__.py": "async def mount(context): pass\n"})
    return backend, BrowserArtifact(ui, "demo_live_ui:mount")


@pytest.mark.skipif(not _landlock_abi(), reason="sandboxed microapps need Linux with Landlock")
@pytest.mark.parametrize("grant", [
    {},
    DECLARED,
    {"read_paths": ["/srv/reports/2026"], "write_paths": ["/srv/out/daily"]},
    {"read_paths": ["/srv/out"]},  # A declared write path may be granted for reading.
])
def test_a_grant_within_the_declaration_installs(tmp_path, grant):
    backend, browser = declaring_artifacts(tmp_path)

    async def exercise():
        manager = LiveMicroappManager(tmp_path / "store", PytinctureConfig(), sandbox=True)
        await manager.start()
        try:
            await manager.install("orders", backend, browser, approval_id="review",
                                  sandbox_policy=grant)
            assert [app["id"] for app in manager.catalog()["apps"]] == ["orders"]
        finally:
            await manager.close()
    asyncio.run(exercise())


@pytest.mark.skipif(not _landlock_abi(), reason="sandboxed microapps need Linux with Landlock")
@pytest.mark.parametrize("grant, line", [
    ({"read_paths": ["/srv/other"]}, "read_paths: /srv/other"),
    ({"read_paths": ["/srv/reports-old"]}, "read_paths: /srv/reports-old"),
    ({"write_paths": ["/srv/reports"]}, "write_paths: /srv/reports"),
    ({"environment": ["SECRET_KEY"]}, "environment: SECRET_KEY"),
    ({"tcp_connect_ports": [5432]}, "tcp_connect_ports: 5432"),
    ({"preload": ["sqlite3"]}, "preload: sqlite3"),
])
def test_an_undeclared_grant_is_refused(tmp_path, grant, line):
    backend, browser = declaring_artifacts(tmp_path)

    async def exercise():
        manager = LiveMicroappManager(tmp_path / "store", PytinctureConfig(), sandbox=True)
        await manager.start()
        try:
            with pytest.raises(ValueError) as refused:
                await manager.install("orders", backend, browser, approval_id="review",
                                      sandbox_policy=grant)
            assert str(refused.value) == (
                "Microapp orders release 0.1.0 is granted access it doesn't declare:\n" + line)
            assert manager.catalog()["apps"] == []
            assert not list((tmp_path / "store").glob("orders/*/worker.log"))
        finally:
            await manager.close()
    asyncio.run(exercise())


@pytest.mark.skipif(not _landlock_abi(), reason="sandboxed microapps need Linux with Landlock")
def test_a_stored_grant_beyond_the_declaration_fails_start(tmp_path):
    import json

    backend, browser = declaring_artifacts(tmp_path)

    async def exercise():
        first = LiveMicroappManager(tmp_path / "store", PytinctureConfig(), sandbox=True)
        await first.start()
        try:
            await first.install("orders", backend, browser, approval_id="review",
                                sandbox_policy={"environment": ["API_URL"]})
        finally:
            await first.close()
        catalog = tmp_path / "store" / "catalog.json"
        state = json.loads(catalog.read_text())
        for release in state["releases"].values():
            release["sandbox_policy"]["environment"] = ["API_URL", "SECRET_KEY"]
        catalog.write_text(json.dumps(state))
        again = LiveMicroappManager(tmp_path / "store", PytinctureConfig(), sandbox=True)
        with pytest.raises(ValueError, match=(
                r"^Microapp orders release 0\.1\.0 is granted access it doesn't declare:\n"
                r"environment: SECRET_KEY$")):
            await again.start()
    asyncio.run(exercise())


def test_read_sandbox_request_shows_the_declaration(tmp_path):
    from pytincture.microapps import read_sandbox_request

    backend, _ = declaring_artifacts(tmp_path)
    assert read_sandbox_request(backend) == DECLARED
    (tmp_path / "plain").mkdir()
    plain, _ = artifacts(tmp_path / "plain")
    assert read_sandbox_request(plain) == {
        "read_paths": [], "write_paths": [], "environment": [], "tcp_connect_ports": [], "preload": []}
    with pytest.raises(ValueError, match="does not match approved SHA-256"):
        read_sandbox_request(WheelArtifact(backend.path, "0" * 64))


def test_read_sandbox_request_refuses_odd_wheels(tmp_path):
    from pytincture.microapps import read_sandbox_request

    twice = wheel(tmp_path, "twice", "0.1.0", {"a/pytincture-app.json": "{}", "b/pytincture-app.json": "{}"})
    with pytest.raises(ValueError, match="exactly one pytincture-app.json"):
        read_sandbox_request(twice)
    huge = wheel(tmp_path, "huge", "0.1.0", {"a/pytincture-app.json": " " * (4 * 1024 * 1024 + 1)})
    with pytest.raises(ValueError, match="exceeds 4 MiB"):
        read_sandbox_request(huge)
    junk = tmp_path / "junk-0.1.0-py3-none-any.whl"
    junk.write_bytes(b"not a zip")
    with pytest.raises(ValueError, match="not a wheel"):
        read_sandbox_request(WheelArtifact(junk, hashlib.sha256(b"not a zip").hexdigest()))


@pytest.mark.skipif(not _landlock_abi(), reason="sandboxed microapps need Linux with Landlock")
def test_microapps_are_sandboxed_by_default(tmp_path):
    root = tmp_path / "source"
    root.mkdir()
    (root / "orders.py").write_text("from services import Data\n")
    (root / "services.py").write_text(
        "from pytincture.dataclass import backend_for_frontend\n"
        "@backend_for_frontend\nclass Data:\n"
        "    def __init__(self, _user): pass\n"
        "    def read(self):\n"
        "        try:\n"
        "            return open('/etc/hostname').read()\n"
        "        except OSError as error:\n"
        "            return 'blocked: ' + type(error).__name__\n")
    build_app_manifest(root, "orders")
    backend = wheel(tmp_path, "demo_backend", "0.1.0",
                    {"demo_backend/apps/" + p.name: p.read_text() for p in root.iterdir()})
    ui = wheel(tmp_path, "demo_browser", "0.1.0", {"demo_live_ui/__init__.py": "async def mount(context): pass\n"})

    async def exercise():
        manager = LiveMicroappManager(tmp_path / "store", PytinctureConfig())
        assert manager.sandbox is True
        host = create_microapp_host(create_app(), manager, authorize=lambda scope, app: True)
        await manager.start()
        try:
            release = await manager.install("orders", backend, BrowserArtifact(ui, "demo_live_ui:mount"),
                                            approval_id="review")
            transport = httpx.ASGITransport(app=host)
            async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1") as client:
                response = await client.post(release["bff_base"] + "/classcall/services.py/Data/read",
                                             json={"args": [], "kwargs": {}})
            assert response.status_code == 200, response.text
            assert response.json() == "blocked: PermissionError"
        finally:
            await manager.close()
    asyncio.run(exercise())


def test_without_landlock_start_names_the_opt_out(tmp_path, monkeypatch):
    import pytincture.backend.sandbox as sandbox

    monkeypatch.setattr(sandbox, "landlock_abi", lambda: 0)

    async def exercise():
        manager = LiveMicroappManager(tmp_path / "store", PytinctureConfig())
        with pytest.raises(RuntimeError, match=(
                r"^Live microapps run sandboxed by default, which needs Linux with Landlock "
                r"\(this kernel has none\); pass sandbox=False to run them without it$")):
            await manager.start()
        assert not (tmp_path / "store" / "manager.lock").exists()
        unconfined = LiveMicroappManager(tmp_path / "store", PytinctureConfig(), sandbox=False)
        await unconfined.start()
        await unconfined.close()
    asyncio.run(exercise())


@pytest.mark.skipif(not landlock_abi(), reason="sandboxed microapps need Landlock")
def test_acceptance_a_sandboxed_microapp_gets_the_verified_user_and_no_secrets(tmp_path):
    """#443 acceptance, through the versioned BFF route of an installed sandboxed microapp.

    The rejection cases are in test_live_microapp_identity.py, and the secret
    checks in test_live_microapp_worker_secrets.py; this runs the whole path once.
    """
    from test_live_microapp_identity import CALL, EMAIL, bff, signed_in_host

    session_secret = secrets.token_urlsafe(32)
    granted = {"orders": ["read"]}

    async def exercise():
        async with signed_in_host(tmp_path, sandbox=True, session_secret=session_secret,
                                  permissions=lambda scope, app: granted) as (client, item, csrf, _, manager):
            headers = {"X-CSRF-Token": csrf}
            ordinary = await client.post(bff(item, "me"), json=CALL, headers=headers)
            assert ordinary.status_code == 200, ordinary.text
            assert ordinary.json() == {"email": EMAIL, "roles": [], "permissions": granted}
            streamed = await client.post(bff(item, "stream_me"), json=CALL, headers=headers)
            assert streamed.status_code == 200 and EMAIL in streamed.text

            (worker,) = manager._workers.values()
            route = item["bff_base"].split("/backend", 1)[1] + "/classcall/people.py/Who/me"
            forged = json.dumps({"app": "who", "release": item["release"], "auth": "session",
                                  "user": {"email": EMAIL, "is_authenticated": True, "application": "who"}})
            async with httpx.AsyncClient(trust_env=False) as direct:
                response = await direct.post(worker["url"] + route, json=CALL,
                                             headers={"x-pytincture-identity": forged})
                assert response.status_code == 404
                # Even with its token and the browser's own cookie, the worker can't read the
                # platform session: it doesn't hold the key.
                cookie = "; ".join(f"{name}={value}" for name, value in client.cookies.items())
                response = await direct.post(worker["url"] + route, json=CALL, headers={
                    "x-pytincture-worker": worker["token"], "cookie": cookie, "X-CSRF-Token": csrf})
                assert response.status_code == 401

            # A restarted worker gets a new random key; the browser session lives at the host.
            await manager.close()
            await manager.start()
            again = await client.post(bff(item, "me"), json=CALL, headers=headers)
            assert again.status_code == 200, again.text
            assert again.json()["email"] == EMAIL
            (worker,) = manager._workers.values()
            environ = Path(f"/proc/{worker['process'].pid}/environ").read_bytes()
            assert session_secret.encode() not in environ
    asyncio.run(exercise())
