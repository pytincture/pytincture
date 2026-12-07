"""PYTINCTURE_TLS_HYBRID on PyTincture's own listener (#432)."""

import os

import pytest

from pytincture import PytinctureConfig
from pytincture import tls
from pytincture.tls import uvicorn_tls_options


def config(mode):
    return PytinctureConfig(tls_hybrid=mode)


@pytest.fixture
def supported(monkeypatch):
    """A host where every mode is possible: OpenSSL 3.5, Python 3.15, Uvicorn with the hook."""
    monkeypatch.setattr(tls.ssl, "OPENSSL_VERSION_INFO", (3, 5, 0, 0, 0))
    monkeypatch.setattr(tls, "_python_version", lambda: (3, 15))
    monkeypatch.setattr(tls, "_uvicorn_has_context_factory", lambda: True)
    monkeypatch.setattr(tls, "_preflight", lambda *_: None)  # No certificate files here.


def test_unset_passes_the_files_on_unchanged():
    assert uvicorn_tls_options(config(None)) == {}
    assert uvicorn_tls_options(config(None), certfile="cert.pem", keyfile="key.pem") == {
        "ssl_certfile": "cert.pem", "ssl_keyfile": "key.pem"}
    assert uvicorn_tls_options(
        config(None), certfile="cert.pem", keyfile="key.pem", keyfile_password="pw",
    ) == {"ssl_certfile": "cert.pem", "ssl_keyfile": "key.pem", "ssl_keyfile_password": "pw"}


def test_unset_never_checks_the_environment(monkeypatch):
    monkeypatch.setattr(tls.ssl, "OPENSSL_VERSION_INFO", (3, 0, 0, 0, 0))
    monkeypatch.setattr(tls, "_uvicorn_has_context_factory", lambda: False)
    assert uvicorn_tls_options(config(None), certfile="c", keyfile="k") == {
        "ssl_certfile": "c", "ssl_keyfile": "k"}


@pytest.mark.parametrize("mode", ["prefer", "require"])
def test_a_mode_adds_a_context_factory(supported, mode):
    options = uvicorn_tls_options(
        config(mode), certfile="cert.pem", keyfile="key.pem", keyfile_password="pw")
    assert options["ssl_certfile"] == "cert.pem"
    assert options["ssl_keyfile"] == "key.pem"
    assert options["ssl_keyfile_password"] == "pw"
    assert callable(options["ssl_context_factory"])


def test_the_mode_is_read_from_the_environment(supported, monkeypatch):
    monkeypatch.setenv("PYTINCTURE_TLS_HYBRID", "Prefer")
    assert "ssl_context_factory" in uvicorn_tls_options(certfile="c", keyfile="k")


def test_an_unknown_mode_is_refused():
    with pytest.raises(ValueError, match=r"^PYTINCTURE_TLS_HYBRID must be prefer or require \(or unset\)$"):
        PytinctureConfig(tls_hybrid="maybe")
    assert PytinctureConfig(tls_hybrid="  ").tls_hybrid is None
    assert PytinctureConfig(tls_hybrid="REQUIRE").tls_hybrid == "require"


@pytest.mark.parametrize("mode", ["prefer", "require"])
def test_a_mode_without_a_certificate_points_to_the_proxy(supported, mode):
    with pytest.raises(ValueError, match=(
            rf"^PYTINCTURE_TLS_HYBRID={mode} needs ssl_certfile; behind a TLS-terminating "
            r"proxy, set the mode on the proxy instead \(see docs/production-deployment\.md\)$")):
        uvicorn_tls_options(config(mode))


def test_old_openssl_names_its_version(supported, monkeypatch):
    monkeypatch.setattr(tls.ssl, "OPENSSL_VERSION_INFO", (3, 4, 1, 0, 0))
    monkeypatch.setattr(tls.ssl, "OPENSSL_VERSION", "OpenSSL 3.4.1 11 Feb 2025")
    with pytest.raises(ValueError, match=(
            r"^PYTINCTURE_TLS_HYBRID=prefer needs OpenSSL 3\.5 or later; this Python uses "
            r"OpenSSL 3\.4\.1 11 Feb 2025 \(check with python -c 'import ssl; "
            r"print\(ssl\.OPENSSL_VERSION\)'\)$")):
        uvicorn_tls_options(config("prefer"), certfile="c", keyfile="k")


def test_require_before_python_3_15_points_to_prefer_or_the_proxy(supported, monkeypatch):
    monkeypatch.setattr(tls, "_python_version", lambda: (3, 14))
    with pytest.raises(ValueError, match=(
            r"^PYTINCTURE_TLS_HYBRID=require needs Python 3\.15 or later on PyTincture's own "
            r"listener; use prefer, or require on the TLS-terminating proxy "
            r"\(see docs/production-deployment\.md\)$")):
        uvicorn_tls_options(config("require"), certfile="c", keyfile="k")
    assert "ssl_context_factory" in uvicorn_tls_options(config("prefer"), certfile="c", keyfile="k")


def test_old_uvicorn_names_the_version_needed(supported, monkeypatch):
    monkeypatch.setattr(tls, "_uvicorn_has_context_factory", lambda: False)
    with pytest.raises(ValueError, match=(
            r"^PYTINCTURE_TLS_HYBRID=prefer needs Uvicorn 0\.47 or later "
            r"\(it uses ssl_context_factory\)$")):
        uvicorn_tls_options(config("prefer"), certfile="c", keyfile="k")


def test_the_installed_uvicorn_has_the_hook():
    assert tls._uvicorn_has_context_factory()


def test_main_passes_the_options_to_uvicorn(supported, monkeypatch):
    import pytincture.__init__ as launcher

    calls = []
    monkeypatch.setattr(launcher.uvicorn, "run", lambda app, **kwargs: calls.append(kwargs))
    monkeypatch.setenv("PYTINCTURE_TLS_HYBRID", "prefer")
    try:
        launcher.main(9000, "key.pem", "cert.pem")
    finally:
        launcher.set_modules_path(None)
        os.environ.pop("MODULES_PATH", None)
    assert calls[0]["ssl_certfile"] == "cert.pem"
    assert calls[0]["ssl_keyfile"] == "key.pem"
    assert callable(calls[0]["ssl_context_factory"])


def test_launch_service_fails_before_starting_a_process(supported, monkeypatch, tmp_path):
    import pytincture.__init__ as launcher

    started = []

    class Process:
        def __init__(self, **_):
            started.append(True)

    monkeypatch.setattr(launcher, "Process", Process)
    monkeypatch.setenv("PYTINCTURE_TLS_HYBRID", "require")
    try:
        with pytest.raises(ValueError, match="needs ssl_certfile"):
            launcher.launch_service(modules_folder=str(tmp_path))
        assert started == []
    finally:
        launcher.set_modules_path(None)
        for name in ("MODULES_PATH", "BFF_DOCS_PATH", "BFF_DOCS_TITLE"):
            os.environ.pop(name, None)


# --- S-2: the context factory and its handshake check -------------------------

import shutil
import socket
import ssl
import subprocess
import threading
import time

needs_group_api = pytest.mark.skipif(
    not tls._has_group_api(), reason=f"needs Python 3.15's ssl group API ({ssl.OPENSSL_VERSION})")
needs_openssl_cli = pytest.mark.skipif(shutil.which("openssl") is None, reason="needs the openssl CLI")


@pytest.fixture(scope="module")
def certificate(tmp_path_factory):
    if shutil.which("openssl") is None:
        pytest.skip("needs the openssl CLI")
    folder = tmp_path_factory.mktemp("tls")
    subprocess.run(
        ["openssl", "req", "-x509", "-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:prime256v1",
         "-nodes", "-keyout", str(folder / "key.pem"), "-out", str(folder / "cert.pem"),
         "-days", "2", "-subj", "/CN=localhost"],
        check=True, capture_output=True)
    return str(folder / "cert.pem"), str(folder / "key.pem")


def default_context(certificate):
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(*certificate)
    return context


def factory(mode):
    return tls._context_factory(mode)


def connect(port, groups=None, maximum=None):
    """A TLS client against 127.0.0.1:port; the negotiated group and version."""
    client = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    client.check_hostname = False
    client.verify_mode = ssl.CERT_NONE
    if groups:
        client.set_groups(groups)
    if maximum:
        client.maximum_version = maximum
    with socket.create_connection(("127.0.0.1", port), timeout=5) as raw:
        with client.wrap_socket(raw) as sock:
            sock.sendall(b"GET / HTTP/1.1\r\nHost: localhost\r\nConnection: close\r\n\r\n")
            assert sock.recv(12).startswith(b"HTTP/1.1")
            return sock.group(), sock.version()


@pytest.fixture
def serve(certificate, tmp_path, monkeypatch):
    """Run a real Uvicorn server for create_app() with the given mode."""
    import uvicorn
    from pytincture import create_app

    servers = []

    def start(mode):
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            port = probe.getsockname()[1]
        options = uvicorn_tls_options(
            PytinctureConfig(tls_hybrid=mode), certfile=certificate[0], keyfile=certificate[1])
        config = uvicorn.Config(
            create_app(PytinctureConfig(modules_path=str(tmp_path))),
            host="127.0.0.1", port=port, log_level="warning", **options)
        server = uvicorn.Server(config)
        thread = threading.Thread(target=server.run, daemon=True)
        thread.start()
        deadline = time.monotonic() + 10
        while not server.started:
            assert thread.is_alive() and time.monotonic() < deadline, "server did not start"
            time.sleep(0.05)
        servers.append((server, thread))
        return port

    yield start
    for server, thread in servers:
        server.should_exit = True
        thread.join(10)


@needs_group_api
def test_prefer_gives_the_hybrid_group_and_still_serves_classic_clients(serve):
    port = serve("prefer")
    assert connect(port, "x25519:X25519MLKEM768") == ("X25519MLKEM768", "TLSv1.3")
    assert connect(port, "x25519")[0] == "x25519"


@needs_group_api
def test_require_refuses_classic_and_tls12_clients(serve):
    port = serve("require")
    assert connect(port, "x25519:X25519MLKEM768") == ("X25519MLKEM768", "TLSv1.3")
    with pytest.raises(ssl.SSLError):
        connect(port, "x25519")
    with pytest.raises(ssl.SSLError):
        connect(port, maximum=ssl.TLSVersion.TLSv1_2)


@needs_group_api
def test_require_keeps_resumption_on_the_key_exchange(certificate):
    context = factory("require")(None, lambda: default_context(certificate))
    assert context.minimum_version == ssl.TLSVersion.TLSv1_3
    assert context.options & 0x400 == 0
    # Even when something set it beforehand.
    def loose():
        context = default_context(certificate)
        context.options |= 0x400
        return context
    assert factory("require")(None, loose).options & 0x400 == 0


@needs_group_api
def test_a_crypto_policy_that_reorders_groups_fails_at_startup(certificate):
    def classic_first():
        context = default_context(certificate)
        context.set_groups("x25519:X25519MLKEM768")
        return context
    with pytest.raises(ValueError, match=(
            r"^PYTINCTURE_TLS_HYBRID=prefer: a test handshake from a client offering "
            r"x25519:X25519MLKEM768 negotiated x25519, not X25519MLKEM768; check the "
            r"system's OpenSSL configuration or crypto policy for the group order$")):
        factory("prefer")(None, classic_first)
    # require sets the groups itself, so the same policy doesn't matter.
    assert factory("require")(None, classic_first) is not None


@needs_group_api
def test_the_preflight_checks_the_files_before_uvicorn_binds(certificate, monkeypatch):
    with pytest.raises(FileNotFoundError):
        uvicorn_tls_options(config("prefer"), certfile="missing.pem", keyfile="missing.pem")
    checked = []
    real = tls._verify
    monkeypatch.setattr(tls, "_verify", lambda context, mode: checked.append(mode) or real(context, mode))
    uvicorn_tls_options(config("require"), certfile=certificate[0], keyfile=certificate[1])
    assert checked == ["require"]


@pytest.mark.skipif(tls._has_group_api(), reason="the Python 3.13/3.14 path")
def test_prefer_before_python_3_15_leaves_the_context_alone(certificate):
    context = default_context(certificate)
    before = (context.options, context.minimum_version, context.get_ciphers())
    assert factory("prefer")(None, lambda: context) is context
    assert (context.options, context.minimum_version, context.get_ciphers()) == before
    with pytest.raises(ValueError, match="require needs Python 3.15"):
        factory("require")(None, lambda: default_context(certificate))
