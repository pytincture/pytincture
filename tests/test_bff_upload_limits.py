"""@bff_limits upload limits: a raised one is only for callers who pass every check."""

import asyncio
import json
import secrets
import time

import httpx
import pytest
from fastapi.testclient import TestClient

from pytincture import PytinctureConfig, create_app

PASSWORD_HASH = ('$argon2id$v=19$m=65536,t=3,p=4$1nAFATBkZHf7FYm10EoAqw$'
                 'bcQeiCVDJV5nH2dSoHhYtUlyLARtmS1ce7UBSUXokYQ')
MIB = 1024 * 1024
SOURCE = '''from pytincture.dataclass import backend_for_frontend, bff_limits, bff_stream

@backend_for_frontend
class Upload:
    @bff_limits(request_max_bytes="12MiB")
    def big(self, data: str): return len(data)
    @bff_limits(request_max_bytes="12MiB")
    def denied(self, data: str): return len(data)
    @bff_limits(request_max_bytes="12MiB")
    def reads_body(self, data: str): return len(data)
    @bff_limits(request_max_bytes="12MiB")
    def sleepy(self, data: str): return len(data)
    @bff_limits(request_max_bytes="12MiB")
    def public_big(self, data: str): return len(data)
    @bff_limits(request_ingress_timeout_seconds=3)
    def public_slow(self, data: str): return len(data)
    def public_plain(self, data: str): return len(data)
    def plain(self, data: str): return len(data)
    def reads_body_plain(self, data: str): return len(data)
    @bff_limits(request_max_bytes="12MiB")
    @bff_stream()
    def stream(self, data: str):
        yield len(data)
'''
PUBLIC = ("public_big", "public_slow", "public_plain")


class CountingApp:
    """Counts request body bytes the application asked for."""

    def __init__(self, app):
        self.app = app
        self.read = 0

    async def __call__(self, scope, receive, send):
        async def counted():
            message = await receive()
            if message.get("type") == "http.request":
                self.read += len(message.get("body", b""))
            return message
        await self.app(scope, counted if scope["type"] == "http" else receive, send)


def service(tmp_path, **options):
    (tmp_path / "demo.py").write_text("from uploads import Upload\n")
    (tmp_path / "uploads.py").write_text(SOURCE)
    app = create_app(PytinctureConfig(
        modules_path=str(tmp_path), enable_user_login=True, allow_development_auth_origin=True,
        session_https_only=False,
        session_secret=secrets.token_urlsafe(32),
        bff_limit_ceilings={"request_max_bytes": "12MiB", "request_ingress_timeout_seconds": 3},
        environment={
            "ALLOWED_EMAILS": "reader@example.test",
            "AUTH_PASSWORD_HASHES": json.dumps({"reader@example.test": PASSWORD_HASH}),
            "ALLOWED_NOAUTH_CLASSCALLS": json.dumps([
                {"application": "demo", "file": "uploads", "class": "Upload", "function": name}
                for name in PUBLIC]),
        }, **options))

    async def policy(function_name, request, **_):
        if function_name == "denied":
            return False
        if function_name == "sleepy":
            await asyncio.sleep(3)
        if function_name in {"reads_body", "reads_body_plain"}:
            await request.body()
        return True
    app.state.pytincture_backend.set_bff_policy_hook(policy)
    return CountingApp(app)


def login(client):
    transaction = client.get("/demo/auth/mcp").json()
    response = client.post("/demo/auth/mcp", json={
        "email": "reader@example.test", "password": "demo-password",
        "login_csrf_token": transaction["login_csrf_token"],
    })
    assert response.status_code == 200, response.text
    return {"X-CSRF-Token": client.cookies.get("pytincture-dev-csrf")}


def post(client, method, size, headers=None):
    return client.post(f"/demo/classcall/uploads.py/Upload/{method}",
                       json={"data": "x" * size}, headers=headers or {})


@pytest.fixture
def app(tmp_path):
    return service(tmp_path)


def test_callers_who_fail_a_check_send_no_body(app):
    with TestClient(app, base_url="http://127.0.0.1", client=("127.0.0.1", 1234),
                    raise_server_exceptions=False) as client:
        app.read = 0
        assert post(client, "big", 10 * MIB).status_code == 401
        assert app.read == 0
        csrf = login(client)
        app.read = 0
        assert post(client, "big", 10 * MIB).status_code == 403  # no CSRF token
        assert app.read == 0
        assert post(client, "denied", 10 * MIB, csrf).status_code == 403
        assert app.read == 0
        too_big = post(client, "big", 13 * MIB, csrf)
        assert too_big.status_code == 413
        assert too_big.headers["x-pytincture-limit"] == "BFF_REQUEST_MAX_BYTES"
        assert too_big.headers["x-pytincture-limit-value"] == str(12 * MIB)
        assert app.read == 0


def test_an_authorized_caller_sends_the_larger_body(app):
    with TestClient(app, base_url="http://127.0.0.1", client=("127.0.0.1", 1234)) as client:
        csrf = login(client)
        response = post(client, "big", 10 * MIB, csrf)
        assert response.status_code == 200, response.text
        assert response.json() == 10 * MIB
        streamed = post(client, "stream", 10 * MIB, csrf)
        assert streamed.status_code == 200
        assert streamed.text == f"{10 * MIB}\n"
        # Methods without a raised limit keep the global one, read before the checks.
        app.read = 0
        ordinary = post(client, "plain", 9 * MIB, csrf)
        assert ordinary.status_code == 413
        assert ordinary.headers["x-pytincture-limit-value"] == str(8 * MIB)


def test_a_public_method_with_a_raised_limit_accepts_anyone(app):
    with TestClient(app, base_url="http://127.0.0.1", client=("127.0.0.1", 1234)) as client:
        assert post(client, "public_big", 10 * MIB).json() == 10 * MIB


def test_a_policy_hook_cannot_read_a_raised_methods_body(app):
    with TestClient(app, base_url="http://127.0.0.1", client=("127.0.0.1", 1234)) as client:
        csrf = login(client)
        assert post(client, "reads_body_plain", 10, csrf).json() == 10
        with pytest.raises(RuntimeError, match="read after authorization"):
            post(client, "reads_body", 10, csrf)


def test_slow_checks_time_out_and_free_the_upload_slot(tmp_path):
    app = service(tmp_path, bff_call_timeout_seconds=1,
                  bff_request_ingress_max_concurrency_per_peer=1)
    with TestClient(app, base_url="http://127.0.0.1", client=("127.0.0.1", 1234)) as client:
        csrf = login(client)
        assert post(client, "sleepy", 10, csrf).status_code == 504
        assert post(client, "big", 10, csrf).json() == 10


def test_a_raised_upload_timeout_lets_a_slow_body_finish(tmp_path):
    app = service(tmp_path, bff_request_ingress_timeout_seconds=1)
    body = json.dumps({"data": "x" * 10}).encode()

    async def trickle():
        for start in range(0, len(body), 4):
            await asyncio.sleep(0.2)
            yield body[start:start + 4]

    async def exercise(method):
        transport = httpx.ASGITransport(app=app, client=("127.0.0.1", 1234))
        async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1") as client:
            started = time.monotonic()
            response = await client.post(
                f"/demo/classcall/uploads.py/Upload/{method}", content=trickle(),
                headers={"content-type": "application/json"})
            return response, time.monotonic() - started

    with TestClient(app):  # Runs startup.
        slow, took = asyncio.run(exercise("public_slow"))
        assert slow.status_code == 200, slow.text
        assert took > 1
        plain, _ = asyncio.run(exercise("public_plain"))
        assert plain.status_code == 408
        assert plain.headers["x-pytincture-limit"] == "BFF_REQUEST_INGRESS_TIMEOUT_SECONDS"


def test_a_slow_source_check_stays_inside_the_request_budget(tmp_path, monkeypatch):
    from pytincture.backend import bff

    app = service(tmp_path, bff_call_timeout_seconds=1)
    read_contained_file = bff.read_contained_file

    def slow(*args, **kwargs):
        time.sleep(3)
        return read_contained_file(*args, **kwargs)

    with TestClient(app, base_url="http://127.0.0.1", client=("127.0.0.1", 1234),
                    raise_server_exceptions=False) as client:
        csrf = login(client)
        monkeypatch.setattr(bff, "read_contained_file", slow)
        with TestClient(app, base_url="http://127.0.0.1", client=("127.0.0.1", 1234),
                        raise_server_exceptions=False) as signed_out:
            app.read = 0
            started = time.monotonic()
            assert post(signed_out, "big", 10 * MIB).status_code == 401
            assert time.monotonic() - started < 1  # admission reads no source
            assert app.read == 0
        app.read = 0
        started = time.monotonic()
        response = post(client, "big", 10 * MIB, csrf)
        assert response.status_code == 504  # the source check ran under the call timeout
        assert time.monotonic() - started < 2.5
        assert app.read == 0
