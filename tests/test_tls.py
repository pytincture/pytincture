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
