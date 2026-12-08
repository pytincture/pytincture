"""The live microapp host verifies the browser and forwards only the identity (#443).

Through the real host and an installed microapp's versioned BFF route.
Plan: docs/plan-host-verified-identity.md (S-2 to S-5).
"""
import asyncio
import json
import re
import secrets
from contextlib import asynccontextmanager

import httpx
import pytest

from pytincture import PytinctureConfig, create_app
from pytincture.backend.sandbox import landlock_abi
from pytincture.microapps import BrowserArtifact, LiveMicroappManager, create_microapp_host
from pytincture.packaged_apps import build_app_manifest
from test_live_microapps import wheel

EMAIL = "person@example.com"

WHO = '''
from pytincture.dataclass import backend_for_frontend, bff_stream
from pytincture.microapps import platform_permissions

@backend_for_frontend
class Who:
    def __init__(self, _user):
        self._user = _user

    def me(self):
        user = self._user if isinstance(self._user, dict) else {}
        return {"email": user.get("email"), "roles": user.get("roles"),
                "permissions": platform_permissions()}

    def save(self, value):
        return {"saved": value}

    @bff_stream()
    def stream_me(self):
        yield self._user.get("email") if isinstance(self._user, dict) else self._user
'''


def who_artifacts(tmp_path):
    root = tmp_path / "who-source"
    root.mkdir()
    (root / "who.py").write_text("from people import Who\n")
    (root / "people.py").write_text(WHO)
    build_app_manifest(root, "who")
    backend = wheel(tmp_path, "who_backend", "0.1.0",
                    {"who_backend/apps/" + p.name: p.read_text() for p in root.iterdir()})
    browser = wheel(tmp_path, "who_browser", "0.1.0",
                    {"who_live_ui/__init__.py": "async def mount(context):\n    pass\n"})
    return backend, BrowserArtifact(browser, "who_live_ui:mount")


@asynccontextmanager
async def signed_in_host(tmp_path, *, sandbox=False, authorize=None, permissions=None):
    """A real host with dev-email login, the who microapp installed, and a signed-in client."""
    backend, browser = who_artifacts(tmp_path)
    config = PytinctureConfig(modules_path=str(tmp_path / "who-source"),
                              enable_user_login=True, enable_dev_email_login=True,
                              session_secret=secrets.token_urlsafe(32),
                              environment={"ALLOWED_EMAILS": EMAIL})
    base = create_app(config)
    manager = LiveMicroappManager(tmp_path / "store", config, sandbox=sandbox)
    host = create_microapp_host(base, manager, authorize=authorize or (lambda scope, app: True),
                                permissions=permissions)
    await manager.start()
    try:
        item = await manager.install("who", backend, browser, approval_id="review")
        transport = httpx.ASGITransport(app=host)
        async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1") as client:
            page = await client.get("/who/login")
            token = re.search(r'name="login_csrf_token" value="([^"]+)"', page.text).group(1)
            login = await client.post("/who/auth/user", data={
                "email": EMAIL, "password": "password", "login_csrf_token": token})
            assert login.status_code == 303, login.text
            csrf = client.cookies[base.state.pytincture_backend._CSRF_COOKIE]
            yield client, item, csrf, base.state.pytincture_backend, manager
    finally:
        await manager.close()


def bff(item, method):
    return item["bff_base"] + f"/classcall/people.py/Who/{method}"


CALL = {"args": [], "kwargs": {}}


def run(coroutine):
    return asyncio.run(coroutine)


def test_the_signed_in_user_and_permissions_reach_the_worker(tmp_path):
    async def exercise():
        granted = {"orders": ["read"]}
        async with signed_in_host(tmp_path, permissions=lambda scope, app: granted) as (client, item, csrf, _, _m):
            response = await client.post(bff(item, "me"), json=CALL, headers={"X-CSRF-Token": csrf})
            assert response.status_code == 200, response.text
            assert response.json() == {"email": EMAIL, "roles": [], "permissions": granted}
    run(exercise())


@pytest.mark.skipif(not landlock_abi(), reason="sandboxed streaming needs Landlock")
def test_a_streaming_call_in_a_sandboxed_worker_gets_the_user(tmp_path):
    async def exercise():
        async with signed_in_host(tmp_path, sandbox=True) as (client, item, csrf, _, _m):
            response = await client.post(bff(item, "stream_me"), json=CALL, headers={"X-CSRF-Token": csrf})
            assert response.status_code == 200, response.text
            assert EMAIL in response.text
    run(exercise())


def test_the_session_slides_at_the_host_and_the_worker_sets_no_cookies(tmp_path):
    async def exercise():
        async with signed_in_host(tmp_path) as (client, item, csrf, backend, _m):
            response = await client.post(bff(item, "me"), json=CALL, headers={"X-CSRF-Token": csrf})
            assert response.status_code == 200, response.text
            names = [value.split("=", 1)[0] for key, value in response.headers.multi_items()
                     if key.lower() == "set-cookie"]
            assert names == [backend._SESSION_COOKIE]
    run(exercise())


@pytest.mark.parametrize("headers", [{}, {"X-CSRF-Token": "wrong"}], ids=["missing", "wrong"])
def test_a_write_without_the_right_csrf_token_stops_at_the_host(tmp_path, headers):
    async def exercise():
        async with signed_in_host(tmp_path) as (client, item, _csrf, _, _m):
            response = await client.post(bff(item, "save"), json={"args": [1], "kwargs": {}}, headers=headers)
            assert response.status_code == 403
    run(exercise())


def test_an_expired_session_is_refused(tmp_path, monkeypatch):
    async def exercise():
        async with signed_in_host(tmp_path) as (client, item, csrf, backend, _m):
            monkeypatch.setattr(backend, "AUTH_SESSION_ABSOLUTE_MAX_AGE_SECONDS", -1)
            response = await client.post(bff(item, "me"), json=CALL, headers={"X-CSRF-Token": csrf})
            assert response.status_code == 401
    run(exercise())


def test_a_revoked_session_is_refused(tmp_path, monkeypatch):
    async def exercise():
        async with signed_in_host(tmp_path) as (client, item, csrf, backend, _m):
            monkeypatch.setattr(backend, "USE_REDIS_INSTANCE", "true")
            monkeypatch.setattr(backend, "_session_is_revoked", lambda session_id: True)
            response = await client.post(bff(item, "me"), json=CALL, headers={"X-CSRF-Token": csrf})
            assert response.status_code == 401
    run(exercise())


def test_an_app_the_user_cannot_open_is_refused(tmp_path):
    async def exercise():
        async with signed_in_host(tmp_path, authorize=lambda scope, app: app is None) as (client, item, csrf, _, _m):
            response = await client.post(bff(item, "me"), json=CALL, headers={"X-CSRF-Token": csrf})
            assert response.status_code == 403
    run(exercise())


def test_a_client_supplied_identity_is_ignored(tmp_path):
    async def exercise():
        async with signed_in_host(tmp_path) as (client, item, _csrf, _, _m):
            forged = json.dumps({"app": "who", "release": item["id"] if "id" in item else "",
                                 "auth": "session", "user": {"email": "admin@example.com",
                                 "is_authenticated": True, "roles": ["admin"], "application": "who"}})
            client.cookies.clear()
            response = await client.post(bff(item, "me"), json=CALL,
                                         headers={"x-pytincture-identity": forged})
            assert response.status_code == 401
    run(exercise())
