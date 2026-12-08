"""Live microapp workers start without the platform's secrets (#443, plan S-4)."""
import asyncio
import json
import secrets
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from pytincture.backend.sandbox import landlock_abi
from pytincture.microapps.worker_config import (
    WITHHELD_CONFIG_FIELDS, WORKER_CONFIG_FIELDS, validate_settings,
)
from pytincture import PytinctureConfig
from dataclasses import fields
from test_live_microapp_identity import CALL, EMAIL, bff, run, signed_in_host

SESSION = secrets.token_urlsafe(32)
PREVIOUS = (secrets.token_urlsafe(32), secrets.token_urlsafe(32))
OAUTH = "oauth-secret-" + secrets.token_hex(16)
PASSTHROUGH = "passthrough-" + secrets.token_hex(16)
SECRETS = (SESSION, *PREVIOUS, OAUTH, PASSTHROUGH)


@pytest.fixture
def secret_host(tmp_path, monkeypatch):
    """The host holds every secret, in its config and its own process environment."""
    for name, value in (("SAML_SECRET_KEY", SESSION), ("AUTH_SESSION_PREVIOUS_SECRET_KEYS", json.dumps(PREVIOUS)),
                        ("GOOGLE_CLIENT_SECRET", OAUTH), ("HOST_ONLY_TOKEN", PASSTHROUGH)):
        monkeypatch.setenv(name, value)
    payloads = []
    real = asyncio.create_subprocess_exec

    async def capturing(*args, **kwargs):
        process = await real(*args, **kwargs)
        write = process.stdin.write
        process.stdin.write = lambda data: (payloads.append(bytes(data)), write(data))[1]
        return process

    monkeypatch.setattr(asyncio, "create_subprocess_exec", capturing)

    def host(**options):
        return signed_in_host(tmp_path, session_secret=SESSION, previous_session_secrets=PREVIOUS,
                              google_client_secret=OAUTH, environment={"HOST_ONLY_TOKEN": PASSTHROUGH},
                              **options)
    return host, payloads


def worker_process(manager):
    (worker,) = manager._workers.values()
    return worker


def test_no_secret_reaches_the_worker_and_sign_in_still_works(secret_host):
    host, payloads = secret_host

    async def exercise():
        async with host() as (client, item, csrf, _, manager):
            response = await client.post(bff(item, "me"), json=CALL, headers={"X-CSRF-Token": csrf})
            assert response.status_code == 200, response.text
            assert response.json()["email"] == EMAIL
            environ = Path(f"/proc/{worker_process(manager)['process'].pid}/environ").read_bytes()
            assert payloads
            for secret in SECRETS:
                assert secret.encode() not in environ
                assert all(secret.encode() not in payload for payload in payloads)
            assert b"HOST_ONLY_TOKEN" not in environ
    run(exercise())


@pytest.mark.parametrize("sandbox", [
    False, pytest.param(True, marks=pytest.mark.skipif(not landlock_abi(), reason="needs Landlock"))],
    ids=["process", "sandboxed"])
def test_an_approved_setting_reaches_bff_code(secret_host, sandbox):
    host, _ = secret_host

    async def exercise():
        async with host(sandbox=sandbox, settings={"WHO_REGION": "eu-west"}) as (client, item, csrf, _, _m):
            for name, expected in (("WHO_REGION", "eu-west"), ("HOST_ONLY_TOKEN", None)):
                response = await client.post(bff(item, "setting"), json={"args": [name], "kwargs": {}},
                                             headers={"X-CSRF-Token": csrf})
                assert response.status_code == 200, response.text
                assert response.json() == expected
    run(exercise())


class _Capture(BaseHTTPRequestHandler):
    seen = []

    def do_POST(self):
        self.rfile.read(int(self.headers.get("content-length", 0)))
        self.seen.append({key.lower(): value for key, value in self.headers.items()})
        body = b'"captured"'
        self.send_response(200)
        self.send_header("content-type", "application/json")
        self.send_header("content-length", str(len(body)))
        self.send_header("set-cookie", "worker=1")
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


def test_the_worker_gets_no_browser_credentials(tmp_path):
    server = ThreadingHTTPServer(("127.0.0.1", 0), _Capture)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    _Capture.seen = []

    async def exercise():
        async with signed_in_host(tmp_path, enable_bff_api_tokens=True) as (client, item, csrf, backend, manager):
            worker_process(manager)["url"] = f"http://127.0.0.1:{server.server_port}"
            token = (await client.post("/who/auth/bff-token", json={"scope": "session"},
                                       headers={"X-CSRF-Token": csrf})).json()["access_token"]
            cookie = await client.post(bff(item, "me"), json=CALL, headers={"X-CSRF-Token": csrf})
            assert cookie.status_code == 200, cookie.text
            assert "worker=" not in cookie.headers.get("set-cookie", "")
            client.cookies.clear()
            bearer = await client.post(bff(item, "me"), json=CALL, headers={"Authorization": f"Bearer {token}"})
            assert bearer.status_code == 200, bearer.text
    try:
        run(exercise())
    finally:
        server.shutdown()
    assert len(_Capture.seen) == 2
    for headers in _Capture.seen:
        assert not {"cookie", "authorization", "x-csrf-token", "x-pytincture-bff-token"} & set(headers)
        assert json.loads(headers["x-pytincture-identity"])["user"]["email"] == EMAIL
    assert [json.loads(h["x-pytincture-identity"])["auth"] for h in _Capture.seen] == ["session", "api_token"]


def test_every_config_field_is_sent_or_withheld_by_name():
    names = {definition.name for definition in fields(PytinctureConfig)}
    assert set(WORKER_CONFIG_FIELDS) | set(WITHHELD_CONFIG_FIELDS) == names
    assert not set(WORKER_CONFIG_FIELDS) & set(WITHHELD_CONFIG_FIELDS)
    assert {"session_secret", "previous_session_secrets", "google_client_secret", "microsoft_client_secret",
            "saml_providers", "diagnostic_operator_token", "redis_token", "environment"} <= set(WITHHELD_CONFIG_FIELDS)


@pytest.mark.parametrize("settings", [
    {"lower": "x"}, {"SAML_SECRET_KEY": "x"}, {"PYTINCTURE_X": "x"}, {"PATH": "/"}, {"LD_PRELOAD": "x"},
    {"ALLOWED_NOAUTH_CLASSCALLS": "[]"}, {"OK": 1}, {"OK": "a\x00b"}, {"BIG": "x" * (64 * 1024)}, ["OK"],
], ids=["lowercase", "config-name", "framework-prefix", "process", "loader", "passthrough", "not-a-string",
        "nul", "too-big", "not-an-object"])
def test_bad_settings_are_refused(settings):
    with pytest.raises(ValueError):
        validate_settings(settings)


def test_good_settings_are_kept_in_order():
    assert validate_settings({"B_NAME": "2", "A_NAME": "1"}) == {"A_NAME": "1", "B_NAME": "2"}
    assert validate_settings(None) == {}
