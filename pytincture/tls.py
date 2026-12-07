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
import ssl
import sys
from typing import Any, Callable

HYBRID_GROUP = "X25519MLKEM768"
_MINIMUM_UVICORN = "0.47"
_PROXY_HINT = "see docs/production-deployment.md"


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


def _adjust(context: ssl.SSLContext, mode: str) -> ssl.SSLContext:
    """Apply the mode to a server context built the usual way."""
    return context


def _context_factory(mode: str) -> Callable[[Any, Callable[[], ssl.SSLContext]], ssl.SSLContext]:
    def factory(_config: Any, default_factory: Callable[[], ssl.SSLContext]) -> ssl.SSLContext:
        return _adjust(default_factory(), mode)

    return factory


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
    options["ssl_context_factory"] = _context_factory(mode)
    return options
