"""Private loopback worker, started only by the deployment-owned manager."""
import json
import hmac
import socket
import sys


_IDENTITY_MAX_BYTES = 16 * 1024


async def _refuse(send, status):
    await send({"type": "http.response.start", "status": status, "headers": []})
    await send({"type": "http.response.body", "body": b""})


def private_app(app, token, app_id, release_id):
    """Accept only the host: its per-worker token, then the identity it verified.

    The identity becomes ``scope["pytincture.asserted_user"]``, a scope key no
    client can set, so the backend trusts it only here (docs/plan-host-verified-identity.md, D-1).
    """
    token = token.encode()

    async def private(scope, receive, send):
        if scope["type"] == "http":
            headers = dict(scope["headers"])
            if not hmac.compare_digest(headers.get(b"x-pytincture-worker", b""), token):
                await _refuse(send, 404)
                return
            scope = dict(scope)
            identity = headers.get(b"x-pytincture-identity")
            if identity is not None:
                if len(identity) > _IDENTITY_MAX_BYTES:
                    await _refuse(send, 400)
                    return
                try:
                    claims = json.loads(identity)
                except ValueError:
                    await _refuse(send, 400)
                    return
                if not isinstance(claims, dict) or not isinstance(claims.get("user"), dict):
                    await _refuse(send, 400)
                    return
                if claims.get("app") != app_id or claims.get("release") != release_id:
                    await _refuse(send, 403)
                    return
                scope["pytincture.asserted_user"] = claims["user"]
                if claims.get("auth") == "api_token":
                    # The host checked the bearer token; keep its limits here.
                    token_info = claims.get("token") if isinstance(claims.get("token"), dict) else {}
                    scope["pytincture.bff_api_token"] = True
                    if token_info.get("scope") is not None:
                        scope["pytincture.bff_api_token_scope"] = token_info["scope"]
                    if isinstance(token_info.get("api_client"), dict):
                        scope["pytincture.api_client"] = token_info["api_client"]
            granted = headers.get(b"x-pytincture-permissions")
            if granted is not None:
                scope["pytincture.platform_permissions"] = json.loads(granted)
            scope["root_path"] = headers.get(b"x-pytincture-root", b"").decode()
            scope["scheme"] = headers.get(b"x-pytincture-scheme", b"http").decode()
            if b"x-pytincture-client" in headers:
                scope["client"] = tuple(json.loads(headers[b"x-pytincture-client"]))
            scope["headers"] = [(k, v) for k, v in scope["headers"] if not k.startswith(b"x-pytincture-")]
        await app(scope, receive, send)

    return private


def run():
    payload = json.loads(sys.stdin.read())
    sandboxed = payload.get("sandboxed", False)
    if not sandboxed:
        # Release code runs in this process, so it imports from the release.
        sys.path.insert(0, payload["site"])
    # Sandboxed: the release is never importable here. Only the confined fork
    # server adds it (BFF_SANDBOX_IMPORT_PATHS), so a release module named like
    # a host module can't run in this process, which holds the configuration.
    from pytincture.configuration import PytinctureConfig
    from pytincture.packaged_apps import create_packaged_app
    import uvicorn

    config = PytinctureConfig.from_env(payload["config"])
    app = create_packaged_app(payload["distribution"], config,
                              expected_version=payload["version"],
                              path=[payload["site"]] if sandboxed else None)
    private = private_app(app, payload["token"], payload.get("app_id"), payload.get("release_id"))

    server = uvicorn.Server(uvicorn.Config(private, log_level="warning", proxy_headers=False,
                                           lifespan="on"))
    import asyncio
    asyncio.run(server.serve(sockets=[socket.socket(fileno=payload["socket"])]))
