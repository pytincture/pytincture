"""Hybrid post-quantum TLS for PyTincture's own HTTPS listener.

``uvicorn_tls_options`` turns ``PYTINCTURE_TLS_HYBRID`` (unset, ``prefer`` or
``require``) and the certificate files into keyword arguments for
``uvicorn.run``. ``launch_service`` uses it, and so can apps that run
``uvicorn.run(create_app(...))`` themselves. Every check runs before Uvicorn
binds and raises ``ValueError`` saying what to change.
"""

from __future__ import annotations

import inspect
import os
from contextlib import contextmanager
import ssl
import sys
from typing import Any, Callable, Iterator

HYBRID_GROUP = "X25519MLKEM768"
_MINIMUM_UVICORN = "0.47"
_PROXY_HINT = "see docs/production-deployment.md"
# OpenSSL's SSL_OP_ALLOW_NO_DHE_KEX: when set, a resumed session may skip the
# key exchange. The ssl module doesn't name it.
_ALLOW_NO_DHE_KEX = 0x400
_CLASSIC_FIRST = "x25519:" + HYBRID_GROUP
_CLASSIC_ONLY = "x25519"


def _uvicorn_has_context_factory() -> bool:
    import uvicorn

    return "ssl_context_factory" in inspect.signature(uvicorn.Config).parameters


def _python_version() -> tuple[int, int]:
    return sys.version_info[:2]


def _check_environment(mode: str) -> None:
    if not _uvicorn_has_context_factory():
        raise ValueError(
            f"PYTINCTURE_TLS_HYBRID={mode} needs Uvicorn {_MINIMUM_UVICORN} or later "
            "(it uses ssl_context_factory)"
        )
    if ssl.OPENSSL_VERSION_INFO < (3, 5):
        raise ValueError(
            f"PYTINCTURE_TLS_HYBRID={mode} needs OpenSSL 3.5 or later; this Python uses "
            f"{ssl.OPENSSL_VERSION} (check with python -c 'import ssl; print(ssl.OPENSSL_VERSION)')"
        )
    if mode == "require" and _python_version() < (3, 15):
        raise ValueError(
            "PYTINCTURE_TLS_HYBRID=require needs Python 3.15 or later on PyTincture's own "
            "listener; use prefer, or require on the TLS-terminating proxy "
            f"({_PROXY_HINT})"
        )


def _has_group_api() -> bool:
    return hasattr(ssl.SSLContext, "set_groups") and hasattr(ssl.SSLObject, "group")


def _handshake(server: ssl.SSLContext, client_groups: str) -> str | None:
    """Negotiate in memory against ``server``; the group, or None if refused."""
    client = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    client.check_hostname = False
    client.verify_mode = ssl.CERT_NONE
    client.set_groups(client_groups)
    server_in, server_out, client_in, client_out = (ssl.MemoryBIO() for _ in range(4))
    server_side = server.wrap_bio(server_in, server_out, server_side=True)
    client_side = client.wrap_bio(client_in, client_out)
    try:
        for _ in range(8):
            for side, outgoing, peer in (
                (client_side, client_out, server_in),
                (server_side, server_out, client_in),
            ):
                try:
                    side.do_handshake()
                except ssl.SSLWantReadError:
                    pass
                data = outgoing.read()
                if data:
                    peer.write(data)
    except ssl.SSLError:
        return None
    return client_side.group()


@contextmanager
def _without_client_certificates(context: ssl.SSLContext) -> Iterator[None]:
    """Let the probe's client, which has no certificate, finish its handshakes.

    The probe checks only the key exchange. With mutual TLS the server would
    otherwise refuse it after the key exchange and report the group as missing.
    The setting is put back before the context is handed to Uvicorn, so the
    live listener still requires client certificates.
    """
    verify_mode = context.verify_mode
    if verify_mode == ssl.CERT_NONE:
        yield
        return
    context.verify_mode = ssl.CERT_NONE
    try:
        yield
    finally:
        context.verify_mode = verify_mode


def _verify(context: ssl.SSLContext, mode: str) -> None:
    """Prove with test handshakes that the context does what the mode promises."""
    with _without_client_certificates(context):
        _probe(context, mode)


def _probe(context: ssl.SSLContext, mode: str) -> None:
    try:
        group = _handshake(context, _CLASSIC_FIRST)
    except ssl.SSLError as error:
        raise ValueError(
            f"PYTINCTURE_TLS_HYBRID={mode}: this OpenSSL ({ssl.OPENSSL_VERSION}) does not "
            f"offer {HYBRID_GROUP} ({error})"
        ) from None
    if group != HYBRID_GROUP:
        raise ValueError(
            f"PYTINCTURE_TLS_HYBRID={mode}: a test handshake from a client offering "
            f"{_CLASSIC_FIRST} negotiated {group or 'nothing'}, not {HYBRID_GROUP}; "
            "check the system's OpenSSL configuration or crypto policy for the group order"
        )
    if mode == "require":
        refused = _handshake(context, _CLASSIC_ONLY)
        if refused is not None:
            raise ValueError(
                "PYTINCTURE_TLS_HYBRID=require: a test handshake from a client offering "
                f"only {_CLASSIC_ONLY} was accepted with {refused}"
            )


def _adjust(context: ssl.SSLContext, mode: str) -> ssl.SSLContext:
    """Apply the mode to a server context built the usual way, then verify it.

    ``prefer`` keeps OpenSSL's default group order, which already puts the
    hybrid group first; an explicit list can lose that. Without Python 3.15's
    group API (3.13 and 3.14) it can't be checked, and the context is unchanged.
    """
    if not _has_group_api():
        if mode == "require":
            raise ValueError(
                "PYTINCTURE_TLS_HYBRID=require needs Python 3.15 or later on PyTincture's "
                f"own listener ({_PROXY_HINT})"
            )
        return context
    if mode == "require":
        try:
            context.set_groups(HYBRID_GROUP)
        except ssl.SSLError as error:
            raise ValueError(
                f"PYTINCTURE_TLS_HYBRID=require: this OpenSSL ({ssl.OPENSSL_VERSION}) does "
                f"not offer {HYBRID_GROUP} ({error})"
            ) from None
        context.minimum_version = ssl.TLSVersion.TLSv1_3
        context.options &= ~_ALLOW_NO_DHE_KEX
    _verify(context, mode)
    return context


def _preflight(
    mode: str,
    certfile: str | os.PathLike[str],
    keyfile: str | os.PathLike[str] | None,
    keyfile_password: str | None,
) -> None:
    """Build and verify a context from the files now, before Uvicorn binds."""
    if not _has_group_api():
        return
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(certfile, keyfile, keyfile_password)
    _adjust(context, mode)


class _HybridContextFactory:
    """Uvicorn's ``ssl_context_factory`` for one mode.

    A module-level class holding only the mode, so it pickles: with
    ``workers`` above 1, Uvicorn sends its config to each worker process.
    """

    def __init__(self, mode: str):
        self.mode = mode

    def __call__(self, _config: Any, default_factory: Callable[[], ssl.SSLContext]) -> ssl.SSLContext:
        return _adjust(default_factory(), self.mode)

    def __repr__(self) -> str:
        return f"{type(self).__name__}({self.mode!r})"


def _context_factory(mode: str) -> _HybridContextFactory:
    return _HybridContextFactory(mode)


def uvicorn_tls_options(
    config: Any = None,
    *,
    certfile: str | os.PathLike[str] | None = None,
    keyfile: str | os.PathLike[str] | None = None,
    keyfile_password: str | None = None,
) -> dict[str, Any]:
    """Keyword arguments for ``uvicorn.run`` that serve HTTPS with the configured mode.

    ``config`` is a ``PytinctureConfig``; ``None`` reads the environment. With
    the mode unset this only passes the certificate files on, exactly as
    before. With ``prefer`` or ``require`` it also installs a context factory.
    """
    if config is None:
        from pytincture import PytinctureConfig

        config = PytinctureConfig.from_env()
    mode = config.tls_hybrid
    options: dict[str, Any] = {}
    if certfile is not None:
        options["ssl_certfile"] = certfile
    if keyfile is not None:
        options["ssl_keyfile"] = keyfile
    if keyfile_password is not None:
        options["ssl_keyfile_password"] = keyfile_password
    if mode is None:
        return options
    if certfile is None:
        raise ValueError(
            f"PYTINCTURE_TLS_HYBRID={mode} needs ssl_certfile; behind a TLS-terminating "
            f"proxy, set the mode on the proxy instead ({_PROXY_HINT})"
        )
    _check_environment(mode)
    _preflight(mode, certfile, keyfile, keyfile_password)
    options["ssl_context_factory"] = _context_factory(mode)
    return options
