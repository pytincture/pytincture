"""Binary files returned by BFF methods, over a real socket (docs/plan-bff-binary-download.md)."""

import socket
import textwrap
import threading
import time

import httpx
import pytest
import uvicorn

from pytincture import PytinctureConfig, create_app

DATA = bytes(range(256)) * 1024  # 256 KiB holding every byte value
MIB = 1024 * 1024

SOURCE = '''
from starlette.responses import JSONResponse, Response, StreamingResponse
from pytincture.dataclass import backend_for_frontend, bff_limits

DATA = bytes(range(256)) * 1024


class Lazy(Response):
    """Empty body; sends another response when it runs."""
    def __init__(self, open_response):
        super().__init__(content=b"")
        self._open_response = open_response

    async def __call__(self, scope, receive, send):
        await self._open_response()(scope, receive, send)


async def chunks(stop_at=None, fail=False):
    for start in range(0, len(DATA), 65536):
        if stop_at is not None and start >= stop_at:
            if fail:
                raise RuntimeError("secret check failed")
            return
        yield DATA[start:start + 65536]


def file(length=len(DATA), **source):
    return StreamingResponse(chunks(**source), media_type="application/octet-stream", headers={
        "Content-Length": str(length), "Content-Disposition": 'attachment; filename="export.bin"',
        "Cache-Control": "no-store"})


@backend_for_frontend
class Exports:
    def __init__(self, _user): pass

    def lazy(self): return Lazy(file)
    def lazy_error(self): return Lazy(lambda: JSONResponse({"error_code": "export_expired", "message": "m"}))
    def lazy_broken(self): return Lazy(lambda: file(stop_at=131072, fail=True))
    def ping(self): return {"ok": True}

    def streamed(self): return file()
    def streamed_short(self): return file(stop_at=131072)
    def streamed_broken(self): return file(stop_at=131072, fail=True)
    def streamed_bad_length(self): return file(length="12abc")

    @bff_limits(stream_max_bytes="100KiB")
    def streamed_too_large(self): return file()

    @bff_limits(stream_max_items=2)
    def streamed_cut_by_a_limit(self): return file()
'''


@pytest.fixture
def serve(tmp_path):
    (tmp_path / "exports.py").write_text(textwrap.dedent(SOURCE))
    servers = []

    def start(**config):
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            port = probe.getsockname()[1]
        app = create_app(PytinctureConfig(modules_path=str(tmp_path), bff_max_concurrency=1, **config))
        server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="critical"))
        thread = threading.Thread(target=server.run, daemon=True)
        thread.start()
        deadline = time.monotonic() + 10
        while not server.started:
            assert thread.is_alive() and time.monotonic() < deadline, "server did not start"
            time.sleep(0.05)
        servers.append((server, thread))
        return f"http://127.0.0.1:{port}/exports/classcall/exports.py/Exports/"

    yield start
    for server, thread in servers:
        server.should_exit = True
        thread.join(10)


def download(base, method):
    """Status, headers and body as a browser would receive them."""
    with httpx.Client(timeout=20) as client:
        with client.stream("POST", base + method, json={"args": [], "kwargs": {}}) as response:
            return response.status_code, response.headers, b"".join(response.iter_raw())


def slot_is_free(base):
    # One BFF slot in all: a second call succeeds only if the first gave it back.
    with httpx.Client(timeout=20) as client:
        return client.post(base + "ping", json={"args": [], "kwargs": {}}).json() == {"ok": True}


# A Response subclass that sends another response --------------------------------


def test_lazy_response_sends_its_inner_headers_and_bytes_unchanged(serve):
    base = serve()
    status, headers, body = download(base, "lazy")
    assert status == 200
    assert headers["content-length"] == str(len(DATA))
    assert headers["content-type"] == "application/octet-stream"
    assert headers["content-disposition"] == 'attachment; filename="export.bin"'
    assert "no-store" in headers["cache-control"]
    assert "content-encoding" not in headers
    assert body == DATA
    assert slot_is_free(base)


def test_lazy_response_can_send_a_json_error_instead(serve):
    base = serve()
    status, headers, body = download(base, "lazy_error")
    assert status == 200
    assert headers["content-type"] == "application/json"
    assert body == b'{"error_code":"export_expired","message":"m"}'


def test_lazy_response_that_fails_mid_body_breaks_the_connection(serve):
    base = serve()
    with pytest.raises(httpx.RemoteProtocolError):
        download(base, "lazy_broken")
    assert slot_is_free(base)


# A StreamingResponse returned directly ------------------------------------------


def test_streamed_response_keeps_its_declared_length(serve):
    base = serve()
    status, headers, body = download(base, "streamed")
    assert status == 200
    assert headers["content-length"] == str(len(DATA))
    assert "transfer-encoding" not in headers
    assert headers["content-type"] == "application/octet-stream"
    assert headers["content-disposition"] == 'attachment; filename="export.bin"'
    assert body == DATA
    assert slot_is_free(base)


@pytest.mark.parametrize("method", ["streamed_short", "streamed_broken", "streamed_cut_by_a_limit"])
def test_streamed_response_that_ends_short_breaks_the_connection(serve, method):
    # A source that stops, one that raises and a stream limit must all look cut off, never complete.
    base = serve()
    with pytest.raises(httpx.RemoteProtocolError):
        download(base, method)
    assert slot_is_free(base)


def test_streamed_response_larger_than_the_limit_is_refused_before_any_body(serve):
    base = serve()
    status, headers, body = download(base, "streamed_too_large")
    assert status == 413
    assert headers["x-pytincture-limit"] == "BFF_STREAM_MAX_BYTES"
    assert headers["x-pytincture-limit-value"] == str(100 * 1024)
    assert DATA[:64] not in body
    assert slot_is_free(base)


def test_malformed_declared_length_is_dropped(serve):
    base = serve()
    status, headers, body = download(base, "streamed_bad_length")
    assert status == 200
    assert "content-length" not in headers
    assert body == DATA
