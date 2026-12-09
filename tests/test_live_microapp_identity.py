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
from pytincture.api_clients import create_client
from pytincture.backend.sandbox import landlock_abi
from pytincture.microapps import BrowserArtifact, LiveMicroappManager, create_microapp_host
from pytincture.packaged_apps import build_app_manifest
from test_live_microapps import wheel

EMAIL = "person@example.com"

WHO = '''
from pytincture.dataclass import backend_for_frontend, bff_external, bff_stream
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

    def setting(self, name):
        import os
        return os.environ.get(name)

    @bff_external
    def ext_me(self):
        return self.me()

    @bff_external
    def ext_other(self):
        return "other"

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
async def signed_in_host(tmp_path, *, sandbox=False, authorize=None, permissions=None,
                         environment=None, settings=None, wrap=None, **options):
    """A real host with dev-email login, the who microapp installed, and a signed-in client."""
    backend, browser = who_artifacts(tmp_path)
    options.setdefault("session_secret", secrets.token_urlsafe(32))
    config = PytinctureConfig(modules_path=str(tmp_path / "who-source"),
                              enable_user_login=True, enable_dev_email_login=True,
                              environment={"ALLOWED_EMAILS": EMAIL, **(environment or {})}, **options)
    base = create_app(config)
    manager = LiveMicroappManager(tmp_path / "store", config, sandbox=sandbox)
    outer, extra = (base, {}) if wrap is None else (wrap(base), {"pytincture_app": base})
    host = create_microapp_host(outer, manager, authorize=authorize or (lambda scope, app: True),
                                permissions=permissions, **extra)
    await manager.start()
    try:
        extra = {} if settings is None else {"settings": settings}
        item = await manager.install("who", backend, browser, approval_id="review", **extra)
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


class PassThrough:
    """ASGI middleware that hides the PyTincture app's state, as most wrappers do."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        await self.app(scope, receive, send)


def test_a_wrapped_base_app_still_verifies_the_session(tmp_path):
    # Stephen's review on #449: a wrapper hid the session verifier and the call was 401.
    async def exercise():
        async with signed_in_host(tmp_path, wrap=PassThrough) as (client, item, csrf, _, _m):
            response = await client.post(bff(item, "me"), json=CALL, headers={"X-CSRF-Token": csrf})
            assert response.status_code == 200, response.text
            assert response.json()["email"] == EMAIL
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


async def session_token(client, csrf, scope):
    response = await client.post("/who/auth/bff-token", json={"scope": scope}, headers={"X-CSRF-Token": csrf})
    assert response.status_code == 200, response.text
    return response.json()["access_token"]


def bearer(token):
    return {"Authorization": f"Bearer {token}"}


def test_a_session_token_reaches_the_worker_with_its_scope_limits(tmp_path):
    async def exercise():
        async with signed_in_host(tmp_path, enable_bff_api_tokens=True) as (client, item, csrf, _, _m):
            session = await session_token(client, csrf, "session")
            external = await session_token(client, csrf, "external")
            client.cookies.clear()
            response = await client.post(bff(item, "me"), json=CALL, headers=bearer(session))
            assert response.status_code == 200, response.text
            assert response.json()["email"] == EMAIL
            # An external-scope token reaches only @bff_external methods, as on a standalone app.
            assert (await client.post(bff(item, "me"), json=CALL, headers=bearer(external))).status_code == 403
            response = await client.post(bff(item, "ext_me"), json=CALL, headers=bearer(external))
            assert response.status_code == 200, response.text
            assert response.json()["email"] == EMAIL
    run(exercise())


def test_a_client_credentials_token_keeps_its_grants(tmp_path):
    registry = str(tmp_path / "clients.sqlite3")
    credentials = create_client(registry, "who", [{"module": "people", "class": "Who", "methods": ["ext_me"]}],
                                client_id="integration")

    async def exercise():
        async with signed_in_host(tmp_path, enable_bff_api_tokens=True,
                                  bff_api_client_registry=registry) as (client, item, _csrf, _, _m):
            client.cookies.clear()
            issued = await client.post("/who/auth/client-token", json={
                "grant_type": "client_credentials", "client_id": "integration",
                "client_secret": credentials["client_secret"]})
            assert issued.status_code == 200, issued.text
            token = issued.json()["access_token"]
            assert (await client.post(bff(item, "ext_me"), json=CALL, headers=bearer(token))).status_code == 200
            assert (await client.post(bff(item, "ext_other"), json=CALL, headers=bearer(token))).status_code == 403
            assert (await client.post(bff(item, "me"), json=CALL, headers=bearer(token))).status_code == 403
    run(exercise())


def test_a_bad_token_stops_at_the_host(tmp_path):
    async def exercise():
        async with signed_in_host(tmp_path, enable_bff_api_tokens=True) as (client, item, csrf, backend, _m):
            token = await session_token(client, csrf, "session")
            client.cookies.clear()
            assert (await client.post(bff(item, "me"), json=CALL, headers=bearer(token + "x"))).status_code == 401
            other = backend._bff_api_token_serializer().dumps({
                "version": 1, "application": "other", "scope": "session", "session": {}})
            assert (await client.post(bff(item, "me"), json=CALL, headers=bearer(other))).status_code == 403
    run(exercise())


def test_a_live_call_works_with_replay_tokens_on(tmp_path):
    # Live routes don't support request proofs (plan Q-2, D-15): workers don't ask for them.
    async def exercise():
        async with signed_in_host(tmp_path, enable_bff_replay_tokens=True) as (client, item, csrf, _, _m):
            response = await client.post(bff(item, "me"), json=CALL, headers={"X-CSRF-Token": csrf})
            assert response.status_code == 200, response.text
    run(exercise())


class EnvironmentStub:
    prefix = "/apps"
    asset_origins = ("https://assets.example.com",)

    def read_manifest(self):
        return None


def test_pytincture_app_must_be_a_pytincture_app_and_excludes_identify(tmp_path):
    base = create_app(PytinctureConfig(modules_path=str(tmp_path)))
    allow = lambda scope, app: True
    with pytest.raises(TypeError, match="create_app"):
        create_microapp_host(base, EnvironmentStub(), authorize=allow, pytincture_app=PassThrough(base))
    with pytest.raises(TypeError, match="not both"):
        create_microapp_host(PassThrough(base), EnvironmentStub(), authorize=allow,
                             pytincture_app=base, identify=lambda scope: None)


def test_a_wrapped_app_without_pytincture_app_is_logged_and_gets_the_environment_state(tmp_path, caplog):
    base = create_app(PytinctureConfig(modules_path=str(tmp_path)))
    allow = lambda scope, app: True
    with caplog.at_level("WARNING", logger="pytincture.microapps.host"):
        create_microapp_host(PassThrough(base), EnvironmentStub(), authorize=allow)
    assert "pytincture_app=" in caplog.text
    create_microapp_host(PassThrough(base), EnvironmentStub(), authorize=allow, pytincture_app=base)
    # The base app's own pages read the environment catalog from its state, not the wrapper's.
    assert base.state.pytincture_environment_catalog_url == "/apps/catalog"
