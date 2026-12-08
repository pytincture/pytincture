"""Live microapp workers trust only the identity their host verified (#443).

Plan: docs/plan-host-verified-identity.md.
"""
import asyncio
import json
import secrets

import httpx
import pytest

from pytincture import PytinctureConfig, create_app
from pytincture.microapps.worker import private_app

TOKEN = "worker-token-" + "0" * 20
APP_ID = "orders"
RELEASE = "a" * 64

SERVICES = '''
from pytincture.dataclass import backend_for_frontend, bff_policy

@backend_for_frontend
class Data:
    def __init__(self, _user):
        self._user = _user

    def who(self):
        if isinstance(self._user, dict):
            return {"email": self._user.get("email"), "roles": self._user.get("roles")}
        return self._user

    def save(self, value):
        return {"saved": value}

    @bff_policy(role="admin")
    def admin_only(self):
        return "admin"

    def open(self):
        return "public"
'''

POLICY_HOOK = '''
def check(user, policy, **_):
    role = policy.get("role")
    return role is None or (isinstance(user, dict) and role in (user.get("roles") or []))
'''


def user(email="person@example.com", roles=("staff",), application="orders"):
    return {"session_version": 2, "email": email, "name": "Person", "picture": None,
            "auth_type": "dev_email", "roles": list(roles), "is_authenticated": True,
            "application": application}


def identity(claims=None, app=APP_ID, release=RELEASE):
    return json.dumps({"app": app, "release": release, "auth": "session",
                       "user": claims if claims is not None else user()})


@pytest.fixture
def worker(tmp_path, monkeypatch):
    modules = tmp_path / "modules"
    modules.mkdir()
    (modules / "orders.py").write_text("from services import Data\n")
    (modules / "services.py").write_text(SERVICES)
    hooks = tmp_path / "hooks"
    hooks.mkdir()
    (hooks / "identity_policy.py").write_text(POLICY_HOOK)
    monkeypatch.syspath_prepend(str(hooks))

    def build(*, require_public_bff_token=False):
        config = PytinctureConfig(
            modules_path=str(modules), enable_user_login=True, enable_dev_email_login=True,
            require_public_bff_token=require_public_bff_token,
            enable_bff_api_tokens=require_public_bff_token,
            session_secret=secrets.token_urlsafe(32),
            environment={"ALLOWED_EMAILS": "person@example.com",
                         "BFF_POLICY_HOOK_PATH": "identity_policy.check",
                         "ALLOWED_NOAUTH_CLASSCALLS": json.dumps([
                             {"file": "services.py", "class": "Data", "function": "open",
                              "application": "orders"}])})
        return private_app(create_app(config), TOKEN, APP_ID, RELEASE)

    return build


def call(app, method, *, headers=None, body=None, verb="POST"):
    async def go():
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1") as client:
            return await client.request(
                verb, f"/orders/classcall/services.py/Data/{method}",
                json=body if body is not None else {"args": [], "kwargs": {}},
                headers={"x-pytincture-worker": TOKEN, **(headers or {})})
    return asyncio.run(go())


def test_a_verified_identity_reaches_user(worker):
    response = call(worker(), "who", headers={"x-pytincture-identity": identity()})
    assert response.status_code == 200, response.text
    assert response.json() == {"email": "person@example.com", "roles": ["staff"]}


def test_without_an_identity_a_protected_method_is_refused(worker):
    assert call(worker(), "who").status_code == 401


def test_the_identity_needs_the_worker_token(worker):
    response = call(worker(), "who", headers={"x-pytincture-worker": "wrong",
                                             "x-pytincture-identity": identity()})
    assert response.status_code == 404


@pytest.mark.parametrize("app, release", [("other", RELEASE), (APP_ID, "b" * 64)],
                         ids=["other-app", "other-release"])
def test_an_identity_for_another_app_or_release_is_refused(worker, app, release):
    response = call(worker(), "who", headers={"x-pytincture-identity": identity(app=app, release=release)})
    assert response.status_code == 403


@pytest.mark.parametrize("value", ["not json", json.dumps(["list"]), json.dumps({"app": APP_ID}),
                                   "x" * (16 * 1024 + 1)],
                         ids=["not-json", "not-an-object", "no-user", "too-big"])
def test_a_malformed_identity_is_refused(worker, value):
    assert call(worker(), "who", headers={"x-pytincture-identity": value}).status_code == 400


def test_the_identity_header_never_reaches_the_app(worker):
    # The private wrapper strips every x-pytincture-* header, the identity included.
    seen = {}

    async def app(scope, receive, send):
        seen.update(headers=dict(scope["headers"]), user=scope.get("pytincture.asserted_user"))
        await send({"type": "http.response.start", "status": 204, "headers": []})
        await send({"type": "http.response.body", "body": b""})

    call(private_app(app, TOKEN, APP_ID, RELEASE), "who", headers={"x-pytincture-identity": identity()})
    assert b"x-pytincture-identity" not in seen["headers"]
    assert seen["user"]["email"] == "person@example.com"


def test_policies_still_apply_to_an_asserted_user(worker):
    app = worker()
    assert call(app, "admin_only", headers={"x-pytincture-identity": identity()}).status_code == 403
    admin = identity(user(roles=("staff", "admin")))
    assert call(app, "admin_only", headers={"x-pytincture-identity": admin}).json() == "admin"


def test_the_application_audience_still_applies(worker):
    other = identity(user(application="billing"))
    assert call(worker(), "who", headers={"x-pytincture-identity": other}).status_code == 403


def test_a_public_method_works_with_and_without_an_identity(worker):
    app = worker()
    assert call(app, "open").json() == "public"
    assert call(app, "open", headers={"x-pytincture-identity": identity()}).json() == "public"


def test_require_public_bff_token_accepts_an_asserted_user(worker):
    app = worker(require_public_bff_token=True)
    assert call(app, "open").status_code == 401
    assert call(app, "open", headers={"x-pytincture-identity": identity()}).json() == "public"


def test_a_write_with_an_asserted_user_needs_no_csrf_token(worker):
    # The host checked CSRF before forwarding (plan D-3).
    response = call(worker(), "save", headers={"x-pytincture-identity": identity(),
                                               "origin": "https://elsewhere.example"},
                    body={"args": [5], "kwargs": {}})
    assert response.status_code == 200, response.text
    assert response.json() == {"saved": 5}


def test_a_write_without_an_identity_still_runs_the_browser_checks(worker):
    response = call(worker(), "open", headers={"origin": "https://elsewhere.example"})
    assert response.status_code == 403
