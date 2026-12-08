"""Typed, validated configuration for isolated Pytincture applications."""

from __future__ import annotations

import ipaddress
import json
import math
import os
import re
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field, fields
from pathlib import Path
from types import MappingProxyType
from typing import Iterator, Mapping, Optional
from urllib.parse import urlparse

from packaging.utils import canonicalize_name
from packaging.version import InvalidVersion, Version

from pytincture.backend.application_admission import canonical_application_admission
from pytincture.backend.limit_overrides import canonical_limit_ceilings, parse_limit_ceilings
from pytincture.backend.safe_paths import validate_application_name
from pytincture.backend.storage import validate_redis_url
from pytincture.backend.microsoft import valid_microsoft_tenant_id
from pytincture.backend.widget_trust import canonical_widget_trust_policy


def _is_literal_loopback_host(value: str) -> bool:
    candidate = value.strip()
    try:
        return ipaddress.ip_address(candidate).is_loopback
    except ValueError:
        pass
    try:
        parsed = urlparse(f"//{candidate}")
        if not parsed.hostname or parsed.username is not None or parsed.password is not None:
            return False
        parsed.port
        return ipaddress.ip_address(parsed.hostname).is_loopback
    except ValueError:
        return False


def _is_literal_loopback_origin(value: str) -> bool:
    try:
        parsed = urlparse(value)
        if parsed.scheme not in {"http", "https"} or not parsed.hostname:
            return False
        parsed.port
        return ipaddress.ip_address(parsed.hostname).is_loopback
    except ValueError:
        return False


def _canonical_browser_connect_origin(value: str) -> str:
    candidate = str(value)
    if not candidate or candidate != candidate.strip():
        raise ValueError("browser connect origins must not contain surrounding whitespace")
    try:
        parsed = urlparse(candidate)
        port = parsed.port
    except ValueError as exc:
        raise ValueError(f"invalid browser connect origin: {candidate!r}") from exc
    if (
        parsed.scheme.lower() not in {"https", "wss"}
        or not parsed.hostname
        or parsed.username is not None
        or parsed.password is not None
        or parsed.path
        or parsed.params
        or parsed.query
        or parsed.fragment
        or "*" in candidate
    ):
        raise ValueError(
            "browser connect origins must be exact HTTPS or WSS origins "
            "without credentials, wildcards, paths, queries, or fragments"
        )

    hostname = parsed.hostname
    try:
        address = ipaddress.ip_address(hostname)
    except ValueError:
        if not re.fullmatch(
            r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?"
            r"(?:\.[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?)*",
            hostname,
        ):
            raise ValueError(f"invalid browser connect origin host: {hostname!r}")
        canonical_host = hostname.casefold()
    else:
        canonical_host = f"[{address.compressed}]" if address.version == 6 else str(address)

    canonical = f"{parsed.scheme.lower()}://{canonical_host}"
    if port is not None:
        canonical += f":{port}"
    if candidate.casefold() != canonical.casefold():
        raise ValueError(
            "browser connect origins must use canonical origin-only syntax"
        )
    return canonical


def canonical_browser_connect_origins(values: object) -> tuple[str, ...]:
    origins = tuple(values or ())
    canonical = tuple(_canonical_browser_connect_origin(value) for value in origins)
    if len(set(canonical)) != len(canonical):
        raise ValueError("browser connect origins must not contain duplicates")
    return canonical


def canonical_widget_public_index_specs(values: object) -> tuple[str, ...]:
    """Return exact normalized widget specs explicitly allowed from PyPI."""

    specs: list[str] = []
    for raw in tuple(values or ()):
        if not isinstance(raw, str) or raw != raw.strip():
            raise ValueError(
                "widget public-index allowlist entries must be exact name==version strings"
            )
        distribution, separator, version_text = raw.partition("==")
        if not separator or "==" in version_text:
            raise ValueError(
                "widget public-index allowlist entries must be exact name==version strings"
            )
        try:
            normalized_distribution = canonicalize_name(
                distribution, validate=True
            )
            version = Version(version_text)
        except (InvalidVersion, ValueError) as exc:
            raise ValueError(
                "widget public-index allowlist entries must be exact name==version strings"
            ) from exc
        specs.append(f"{normalized_distribution}=={version}")
    if len(set(specs)) != len(specs):
        raise ValueError("widget public-index allowlist must not contain duplicates")
    return tuple(specs)


_COOKIE_NAMESPACE_PATTERN = re.compile(r"^[a-z](?:[a-z0-9-]{0,30}[a-z0-9])?$")


def validate_cookie_namespace(value: object) -> str:
    """Return the cookie-name stem shared by one application's auth cookies.

    Browsers scope cookies by host, never by port, so two applications on one
    host must not share cookie names. The stem stays lowercase ASCII so every
    derived name is a valid RFC 6265 token and the ``__Host-``/``-dev-``
    structure the browser runtime checks remains unambiguous.
    """
    candidate = str(value).strip()
    if not _COOKIE_NAMESPACE_PATTERN.fullmatch(candidate) or "--" in candidate:
        raise ValueError(
            "cookie_namespace must be 1-32 lowercase letters, digits, or single "
            "hyphens, starting with a letter and not ending with a hyphen"
        )
    return candidate


def _setting(default, env: str, description: str, *, repr: bool = True, kw_only: bool = False):
    return field(
        default=default,
        repr=repr,
        kw_only=kw_only,
        metadata={"env": env, "description": description},
    )


def _bool(value: object) -> bool:
    if isinstance(value, bool):
        return value
    normalized = str(value).strip().lower()
    if normalized in {"1", "true", "yes", "on"}:
        return True
    if normalized in {"0", "false", "no", "off", ""}:
        return False
    raise ValueError(f"expected a boolean value, received {value!r}")


def modules_path_appears_writable(path: str | Path) -> bool:
    """Best-effort check using the effective service account and mount flags."""

    candidate = Path(path)
    try:
        stat = os.statvfs(candidate)
        readonly_flag = getattr(os, "ST_RDONLY", 1)
        if stat.f_flag & readonly_flag:
            return False
    except (AttributeError, OSError):
        pass
    try:
        return os.access(candidate, os.W_OK, effective_ids=True)
    except (NotImplementedError, TypeError):
        return os.access(candidate, os.W_OK)


def _csv(value: object) -> tuple[str, ...]:
    if value in (None, ""):
        return ()
    if isinstance(value, str):
        return tuple(item.strip() for item in value.split(",") if item.strip())
    return tuple(str(item).strip() for item in value if str(item).strip())


def _json_or_csv(value: object) -> tuple[str, ...]:
    if not isinstance(value, str) or not value.strip():
        return _csv(value)
    try:
        decoded = json.loads(value)
    except json.JSONDecodeError:
        return _csv(value)
    if not isinstance(decoded, list) or any(not isinstance(item, str) for item in decoded):
        raise ValueError("expected a JSON list of strings")
    return tuple(decoded)


@dataclass(frozen=True, slots=True)
class PytinctureConfig:
    """Configuration for one Pytincture ASGI application.

    Constructing the dataclass uses explicit values and safe defaults.
    ``from_env()`` applies process/provided environment values, then keyword
    overrides. Explicit keyword overrides therefore have highest precedence.
    """

    modules_path: str = _setting(".", "MODULES_PATH", "Application module root.")
    require_readonly_modules_path: bool = _setting(
        False,
        "PYTINCTURE_REQUIRE_READONLY_MODULES_PATH",
        "Fail startup when the effective service account can write the module root.",
    )
    default_application: Optional[str] = _setting(
        None, "PYTINCTURE_DEFAULT_APPLICATION", "Optional application for the root redirect."
    )
    browser_runtime: str = _setting(
        "pyodide", "PYTINCTURE_BROWSER_RUNTIME",
        "Default engine: pyodide or micropython. MicroPython requires explicit portable-bundle delivery.",
    )
    delivery_mode: str = _setting(
        "legacy-package", "PYTINCTURE_DELIVERY_MODE",
        "Application delivery: legacy-package (default) or portable-bundle; independent of the engine.",
    )
    allow_runtime_selection: bool = _setting(
        False, "PYTINCTURE_ALLOW_RUNTIME_SELECTION",
        "Development/testing only: allow the runtime query parameter; keep false in production.",
    )
    enable_service_worker: bool = _setting(
        True, "PYTINCTURE_ENABLE_SERVICE_WORKER",
        "Enable application-scoped framework asset caching in the browser.",
        kw_only=True,
    )
    favicon_folder: Optional[str] = _setting(
        None, "PYTINCTURE_FAVICON_FOLDER", "Optional favicon file/directory."
    )
    cors_allowed_origins: tuple[str, ...] = _setting(
        (), "CORS_ALLOWED_ORIGINS", "Allowed browser origins."
    )
    browser_connect_origins: tuple[str, ...] = _setting(
        (),
        "PYTINCTURE_BROWSER_CONNECT_ORIGINS",
        "Exact additional HTTPS/WSS origins permitted by browser connect-src.",
    )
    browser_script_origins: tuple[str, ...] = _setting(
        (), "PYTINCTURE_BROWSER_SCRIPT_ORIGINS",
        "Exact additional HTTPS origins permitted by browser script-src; independent of other asset types.",
    )
    browser_style_origins: tuple[str, ...] = _setting(
        (), "PYTINCTURE_BROWSER_STYLE_ORIGINS",
        "Exact additional HTTPS origins permitted by browser style-src; independent of other asset types.",
    )
    browser_font_origins: tuple[str, ...] = _setting(
        (), "PYTINCTURE_BROWSER_FONT_ORIGINS",
        "Exact additional HTTPS origins permitted by browser font-src; independent of other asset types.",
    )
    browser_frame_origins: tuple[str, ...] = _setting(
        (), "PYTINCTURE_BROWSER_FRAME_ORIGINS",
        "Exact additional HTTPS origins permitted by browser frame-src; does not change frame-ancestors or object-src.",
        kw_only=True,
    )
    browser_allow_blob_frames: bool = _setting(
        False, "PYTINCTURE_BROWSER_ALLOW_BLOB_FRAMES",
        "Explicitly allow blob: URLs in browser frame-src; default false. Does not allow object/embed elements.",
        kw_only=True,
    )
    allow_camera: bool = _setting(
        False, "PYTINCTURE_ALLOW_CAMERA",
        "Allow same-origin camera requests through Permissions-Policy; default false.",
    )
    allow_microphone: bool = _setting(
        False, "PYTINCTURE_ALLOW_MICROPHONE",
        "Allow same-origin microphone requests through Permissions-Policy; default false.",
    )
    allow_geolocation: bool = _setting(
        False, "PYTINCTURE_ALLOW_GEOLOCATION",
        "Allow same-origin geolocation requests through Permissions-Policy; default false.",
    )
    allow_payment: bool = _setting(
        False, "PYTINCTURE_ALLOW_PAYMENT",
        "Allow same-origin Payment Request API use through Permissions-Policy; default false.",
    )
    allowed_hosts: tuple[str, ...] = _setting(
        (), "PYTINCTURE_ALLOWED_HOSTS", "Allowed HTTP Host header names."
    )
    canonical_origin: Optional[str] = _setting(
        None,
        "PYTINCTURE_CANONICAL_ORIGIN",
        "Canonical external HTTP(S) origin for authentication callbacks.",
    )
    enable_user_login: bool = _setting(False, "ENABLE_USER_LOGIN", "Enable local user login.")
    enable_dev_email_login: bool = _setting(
        False, "ENABLE_DEV_EMAIL_LOGIN", "Enable loopback-only development email login."
    )
    enable_google_auth: bool = _setting(False, "ENABLE_GOOGLE_AUTH", "Enable Google OAuth.")
    enable_microsoft_auth: bool = _setting(
        False, "ENABLE_MICROSOFT_AUTH", "Enable Microsoft OAuth."
    )
    enable_saml_auth: bool = _setting(False, "ENABLE_SAML_AUTH", "Enable SAML authentication.")
    application_admission: str | Mapping[str, object] = _setting(
        "",
        "AUTH_APPLICATION_ADMISSION",
        "JSON per-application identity admission rules.",
        repr=False,
    )
    google_client_id: str = _setting("", "GOOGLE_CLIENT_ID", "Google OAuth client id.")
    google_client_secret: str = _setting(
        "", "GOOGLE_CLIENT_SECRET", "Google OAuth client secret.", repr=False
    )
    microsoft_client_id: str = _setting(
        "", "MICROSOFT_CLIENT_ID", "Microsoft OAuth client id."
    )
    microsoft_client_secret: str = _setting(
        "", "MICROSOFT_CLIENT_SECRET", "Microsoft OAuth client secret.", repr=False
    )
    microsoft_tenant_id: str = _setting(
        "", "MICROSOFT_TENANT_ID", "Microsoft Entra tenant id, or organizations with the multi-tenant opt-in."
    )
    microsoft_allow_multitenant: bool = _setting(
        False, "MICROSOFT_ALLOW_MULTITENANT", "Default false. Allow work/school accounts across organizations when the tenant id is organizations."
    )
    oauth_initiation_rate_limit_attempts: int = _setting(
        1200,
        "OAUTH_INITIATION_RATE_LIMIT_ATTEMPTS",
        "OAuth login initiations allowed per peer/application/provider window.",
    )
    oauth_callback_rate_limit_attempts: int = _setting(
        600,
        "OAUTH_CALLBACK_RATE_LIMIT_ATTEMPTS",
        "OAuth callbacks allowed per peer/application/provider window.",
    )
    oauth_rate_limit_window_seconds: int = _setting(
        60,
        "OAUTH_RATE_LIMIT_WINDOW_SECONDS",
        "OAuth initiation and callback rate-limit window.",
    )
    oauth_exchange_max_concurrency: int = _setting(
        8,
        "OAUTH_EXCHANGE_MAX_CONCURRENCY",
        "Concurrent OAuth provider exchanges per worker.",
    )
    oauth_exchange_max_queue: int = _setting(
        16,
        "OAUTH_EXCHANGE_MAX_QUEUE",
        "Maximum queued OAuth provider exchanges per worker.",
    )
    oauth_exchange_queue_timeout_seconds: float = _setting(
        1.0,
        "OAUTH_EXCHANGE_QUEUE_TIMEOUT_SECONDS",
        "Maximum OAuth provider-exchange admission wait.",
    )
    oauth_exchange_timeout_seconds: float = _setting(
        15.0,
        "OAUTH_EXCHANGE_TIMEOUT_SECONDS",
        "Overall OAuth provider-exchange deadline.",
    )
    oauth_connect_timeout_seconds: float = _setting(
        5.0,
        "OAUTH_CONNECT_TIMEOUT_SECONDS",
        "OAuth provider connection deadline.",
    )
    oauth_read_timeout_seconds: float = _setting(
        10.0,
        "OAUTH_READ_TIMEOUT_SECONDS",
        "OAuth provider read-idle deadline.",
    )
    oauth_write_timeout_seconds: float = _setting(
        10.0,
        "OAUTH_WRITE_TIMEOUT_SECONDS",
        "OAuth provider write-idle deadline.",
    )
    oauth_pool_timeout_seconds: float = _setting(
        2.0,
        "OAUTH_POOL_TIMEOUT_SECONDS",
        "OAuth provider connection-pool deadline.",
    )
    saml_providers: str = _setting(
        "", "SAML_PROVIDERS", "JSON object or array of SAML identity providers.", repr=False
    )
    saml_idp_entity_id: str = _setting(
        "", "SAML_IDP_ENTITY_ID", "Default SAML identity-provider entity id."
    )
    saml_idp_sso_url: str = _setting(
        "", "SAML_IDP_SSO_URL", "Default SAML identity-provider sign-in URL."
    )
    saml_idp_x509_cert: str = _setting(
        "", "SAML_IDP_X509_CERT", "Default SAML identity-provider certificate."
    )
    saml_transaction_ttl_seconds: int = _setting(
        600,
        "SAML_RELAY_STATE_TTL_SECONDS",
        "Maximum lifetime of a browser-bound one-time SAML transaction.",
    )
    saml_response_max_bytes: int = _setting(
        512 * 1024,
        "SAML_RESPONSE_MAX_BYTES",
        "Maximum decoded SAML response size before signature processing.",
    )
    saml_acs_rate_limit_attempts: int = _setting(
        60,
        "SAML_ACS_RATE_LIMIT_ATTEMPTS",
        "Maximum SAML ACS attempts per peer in one window.",
    )
    saml_acs_rate_limit_window_seconds: int = _setting(
        60,
        "SAML_ACS_RATE_LIMIT_WINDOW_SECONDS",
        "SAML ACS rate-limit window in seconds.",
    )
    saml_validation_max_concurrency: int = _setting(
        2,
        "SAML_VALIDATION_MAX_CONCURRENCY",
        "Concurrent SAML XML/signature validations per worker.",
    )
    saml_validation_max_queue: int = _setting(
        8,
        "SAML_VALIDATION_MAX_QUEUE",
        "Maximum queued SAML validations per worker.",
    )
    saml_validation_queue_timeout_seconds: float = _setting(
        1.0,
        "SAML_VALIDATION_QUEUE_TIMEOUT_SECONDS",
        "Maximum SAML validation admission wait.",
    )
    saml_validation_timeout_seconds: float = _setting(
        10.0,
        "SAML_VALIDATION_TIMEOUT_SECONDS",
        "Maximum wait for one SAML validation stage.",
    )
    saml_public_rate_limit_attempts: int = _setting(
        120,
        "SAML_PUBLIC_RATE_LIMIT_ATTEMPTS",
        "Maximum SAML login and metadata requests per peer in one window.",
    )
    saml_public_rate_limit_window_seconds: int = _setting(
        60,
        "SAML_PUBLIC_RATE_LIMIT_WINDOW_SECONDS",
        "SAML login and metadata rate-limit window in seconds.",
    )
    saml_public_max_concurrency: int = _setting(
        4,
        "SAML_PUBLIC_MAX_CONCURRENCY",
        "Concurrent SAML login and metadata toolkit operations per worker.",
    )
    saml_public_max_queue: int = _setting(
        16,
        "SAML_PUBLIC_MAX_QUEUE",
        "Maximum queued SAML login and metadata toolkit operations per worker.",
    )
    saml_public_queue_timeout_seconds: float = _setting(
        1.0,
        "SAML_PUBLIC_QUEUE_TIMEOUT_SECONDS",
        "Maximum SAML login and metadata toolkit admission wait.",
    )
    saml_public_timeout_seconds: float = _setting(
        10.0,
        "SAML_PUBLIC_TIMEOUT_SECONDS",
        "Maximum wait for one SAML login or metadata toolkit operation.",
    )
    saml_metadata_cache_entries: int = _setting(
        32,
        "SAML_METADATA_CACHE_ENTRIES",
        "Bounded per-worker SAML metadata fingerprints retained.",
    )
    session_secret: str = _setting(
        "", "SAML_SECRET_KEY", "Session signing secret.", repr=False
    )
    previous_session_secrets: tuple[str, ...] = _setting(
        (), "AUTH_SESSION_PREVIOUS_SECRET_KEYS", "Previous signing keys accepted during rotation.", repr=False
    )
    session_max_age_seconds: int = _setting(
        28800, "AUTH_SESSION_MAX_AGE_SECONDS", "Session idle lifetime."
    )
    session_absolute_max_age_seconds: int = _setting(
        86400, "AUTH_SESSION_ABSOLUTE_MAX_AGE_SECONDS", "Absolute authenticated session lifetime."
    )
    session_https_only: Optional[bool] = _setting(
        None, "AUTH_SESSION_HTTPS_ONLY", "Secure-cookie requirement; derived when omitted."
    )
    session_same_site: str = _setting("lax", "AUTH_SESSION_SAME_SITE", "Cookie SameSite policy.")
    cookie_namespace: str = _setting(
        "pytincture",
        "AUTH_COOKIE_NAMESPACE",
        "Stem of the session, CSRF, and SAML handshake cookie names; distinct per application sharing a host.",
    )
    session_max_claim_count: int = _setting(
        32,
        "AUTH_SESSION_MAX_CLAIM_COUNT",
        "Maximum keys retained in an authenticated session identity.",
    )
    session_max_identity_bytes: int = _setting(
        2048,
        "AUTH_SESSION_MAX_IDENTITY_BYTES",
        "Maximum canonical JSON bytes retained for an authenticated identity.",
    )
    session_max_cookie_bytes: int = _setting(
        3800,
        "AUTH_SESSION_MAX_COOKIE_BYTES",
        "Maximum signed browser-session cookie value bytes.",
    )
    max_request_body_bytes: int = _setting(
        16 * 1024 * 1024, "MAX_REQUEST_BODY_BYTES", "Maximum request body size."
    )
    auth_request_ingress_max_concurrency: int = _setting(
        64,
        "AUTH_REQUEST_INGRESS_MAX_CONCURRENCY",
        "Concurrent authentication request-body uploads per worker.",
    )
    auth_request_ingress_max_concurrency_per_peer: int = _setting(
        8,
        "AUTH_REQUEST_INGRESS_MAX_CONCURRENCY_PER_PEER",
        "Concurrent authentication request-body uploads per peer.",
    )
    auth_request_ingress_max_queue: int = _setting(
        128,
        "AUTH_REQUEST_INGRESS_MAX_QUEUE",
        "Maximum queued authentication request-body uploads per worker.",
    )
    auth_request_ingress_queue_timeout_seconds: float = _setting(
        1.0,
        "AUTH_REQUEST_INGRESS_QUEUE_TIMEOUT_SECONDS",
        "Maximum authentication request-body admission wait.",
    )
    auth_request_ingress_total_timeout_seconds: float = _setting(
        30.0,
        "AUTH_REQUEST_INGRESS_TOTAL_TIMEOUT_SECONDS",
        "Maximum total time to upload an authentication request body.",
    )
    auth_request_ingress_idle_timeout_seconds: float = _setting(
        10.0,
        "AUTH_REQUEST_INGRESS_IDLE_TIMEOUT_SECONDS",
        "Maximum pause between authentication request-body chunks.",
    )
    enable_browser_logs: bool = _setting(
        True,
        "ENABLE_BROWSER_LOGS",
        "Accept bounded browser diagnostics for authenticated services.",
    )
    allow_noauth_browser_logs: bool = _setting(
        False,
        "ALLOW_NOAUTH_BROWSER_LOGS",
        "Explicitly expose bounded browser diagnostics in no-auth services.",
    )
    browser_log_max_bytes: int = _setting(
        4096,
        "BROWSER_LOG_MAX_BYTES",
        "Maximum browser diagnostic request bytes.",
    )
    browser_log_rate_limit_attempts: int = _setting(
        60,
        "BROWSER_LOG_RATE_LIMIT_ATTEMPTS",
        "Browser diagnostic requests allowed per peer and window.",
    )
    browser_log_rate_limit_window_seconds: int = _setting(
        60,
        "BROWSER_LOG_RATE_LIMIT_WINDOW_SECONDS",
        "Browser diagnostic rate-limit window in seconds.",
    )
    api_docs_mode: str = _setting(
        "public",
        "PYTINCTURE_API_DOCS_MODE",
        "API documentation mode: public, authenticated, or disabled.",
    )
    api_docs_scope: str = _setting(
        "all", "PYTINCTURE_API_DOCS_SCOPE",
        "Honor class documentation visibility or restrict to external/public methods (all or public).",
    )
    enable_bff_api_tokens: bool = _setting(
        False, "ENABLE_BFF_API_TOKENS",
        "Allow signed-in users to issue short-lived application-scoped BFF bearer tokens.",
    )
    bff_api_client_registry: str = _setting(
        "", "BFF_API_CLIENT_REGISTRY",
        "Private SQLite client registry outside modules_path; enables application credentials when BFF API tokens are enabled.",
    )
    require_public_bff_token: bool = _setting(
        False, "REQUIRE_PUBLIC_BFF_TOKEN",
        "Require a BFF bearer token or authenticated browser session for public BFF methods.",
    )
    diagnostic_details_mode: str = _setting(
        "public",
        "PYTINCTURE_DIAGNOSTIC_DETAILS_MODE",
        "Health/readiness detail mode: public, minimal, or operator.",
    )
    diagnostic_operator_token: str = _setting(
        "",
        "PYTINCTURE_DIAGNOSTIC_OPERATOR_TOKEN",
        "Bearer token for operator-only health/readiness details.",
        repr=False,
    )
    uvicorn_access_log: bool = _setting(
        False,
        "PYTINCTURE_UVICORN_ACCESS_LOG",
        "Enable sanitized path-only Uvicorn access logs.",
    )
    tls_hybrid: Optional[str] = _setting(
        None,
        "PYTINCTURE_TLS_HYBRID",
        "Hybrid post-quantum TLS on PyTincture's own HTTPS listener: prefer or require X25519MLKEM768. Unset changes nothing; behind a TLS-terminating proxy, set it on the proxy.",
    )
    login_rate_limit_attempts: int = _setting(
        20, "AUTH_LOGIN_RATE_LIMIT_ATTEMPTS", "Password attempts per peer and window."
    )
    login_rate_limit_window_seconds: int = _setting(
        60, "AUTH_LOGIN_RATE_LIMIT_WINDOW_SECONDS", "Password rate-limit window."
    )
    login_email_max_chars: int = _setting(
        320, "AUTH_LOGIN_EMAIL_MAX_CHARS", "Maximum submitted email length."
    )
    login_password_max_chars: int = _setting(
        1024, "AUTH_LOGIN_PASSWORD_MAX_CHARS", "Maximum submitted password length."
    )
    login_csrf_ttl_seconds: int = _setting(
        600,
        "AUTH_LOGIN_CSRF_TTL_SECONDS",
        "Lifetime of a one-time password-login CSRF transaction.",
    )
    password_hash_max_concurrency: int = _setting(
        2, "AUTH_PASSWORD_HASH_MAX_CONCURRENCY", "Concurrent password hash checks per worker."
    )
    password_hash_queue_timeout_seconds: float = _setting(
        1.0, "AUTH_PASSWORD_HASH_QUEUE_TIMEOUT_SECONDS", "Password hash admission wait."
    )
    password_hash_timeout_seconds: float = _setting(
        15.0, "AUTH_PASSWORD_HASH_TIMEOUT_SECONDS", "Maximum credential-verifier runtime."
    )
    bff_call_timeout_seconds: float = _setting(
        30.0, "BFF_CALL_TIMEOUT_SECONDS", "Non-streaming BFF timeout."
    )
    bff_max_concurrency: int = _setting(
        32, "BFF_MAX_CONCURRENCY", "Concurrent admitted BFF calls per worker."
    )
    bff_max_queue: int = _setting(
        64, "BFF_MAX_QUEUE", "Maximum queued BFF calls per worker."
    )
    bff_queue_timeout_seconds: float = _setting(
        2.0, "BFF_QUEUE_TIMEOUT_SECONDS", "Maximum BFF admission wait."
    )
    bff_request_ingress_timeout_seconds: float = _setting(
        10.0,
        "BFF_REQUEST_INGRESS_TIMEOUT_SECONDS",
        "Maximum time to upload one BFF request body before execution admission.",
    )
    bff_request_ingress_max_concurrency: int = _setting(
        64,
        "BFF_REQUEST_INGRESS_MAX_CONCURRENCY",
        "Concurrent BFF request-body uploads per worker.",
    )
    bff_request_ingress_max_concurrency_per_peer: int = _setting(
        16,
        "BFF_REQUEST_INGRESS_MAX_CONCURRENCY_PER_PEER",
        "Concurrent BFF request-body uploads per peer.",
    )
    bff_request_ingress_max_queue: int = _setting(
        128,
        "BFF_REQUEST_INGRESS_MAX_QUEUE",
        "Maximum queued BFF request-body uploads per worker.",
    )
    bff_request_ingress_queue_timeout_seconds: float = _setting(
        1.0,
        "BFF_REQUEST_INGRESS_QUEUE_TIMEOUT_SECONDS",
        "Maximum BFF request-body upload admission wait.",
    )
    bff_request_max_bytes: int = _setting(
        8 * 1024 * 1024, "BFF_REQUEST_MAX_BYTES", "Maximum canonical BFF JSON body size."
    )
    bff_request_max_depth: int = _setting(
        32, "BFF_REQUEST_MAX_DEPTH", "Maximum canonical BFF JSON nesting depth."
    )
    bff_request_max_items: int = _setting(
        100_000, "BFF_REQUEST_MAX_ITEMS", "Maximum aggregate BFF JSON container items."
    )
    bff_result_max_bytes: int = _setting(
        50 * 1024 * 1024,
        "BFF_RESULT_MAX_BYTES",
        "Maximum serialized bytes in one ordinary BFF result.",
    )
    bff_result_max_depth: int = _setting(
        32, "BFF_RESULT_MAX_DEPTH", "Maximum ordinary BFF result nesting depth."
    )
    bff_result_max_items: int = _setting(
        1_000_000, "BFF_RESULT_MAX_ITEMS", "Maximum aggregate ordinary BFF result items."
    )
    bff_limit_ceilings: str | Mapping[str, object] = _setting(
        "",
        "BFF_LIMIT_CEILINGS",
        "Optional JSON object of maximum values @bff_limits may declare. Unset entries have no cap (depth stays at most 128), except the upload limits request_max_bytes and request_ingress_timeout_seconds, which can only be raised up to an entry here; a ceiling is never below the global value.",
    )
    bff_limits_lower_only: bool = _setting(
        False,
        "BFF_LIMITS_LOWER_ONLY",
        "Allow @bff_limits only to lower global limits. Always enabled for live microapp workers.",
    )
    bff_execution_mode: str = _setting(
        "trusted-thread",
        "BFF_EXECUTION_MODE",
        "BFF execution mode: trusted-thread, isolated-process, or the experimental Linux sandboxed-process.",
    )
    bff_sandbox_scratch_path: Optional[str] = _setting(
        None,
        "BFF_SANDBOX_SCRATCH_PATH",
        "Experimental: where sandboxed-process BFF children get their scratch folders. Each call writes only to its own folder, `calls/<server>/<n>/`, which is deleted when the call ends.",
        kw_only=True,
    )
    bff_sandbox_scratch_max_bytes: int = _setting(
        128 * 1024 * 1024,
        "BFF_SANDBOX_SCRATCH_MAX_BYTES",
        "Experimental: disk space one sandboxed-process call may use in its own scratch folder (default 128 MiB). A single larger file fails to write; a call over the total is stopped and logged as `sandbox.scratch.limit_exceeded`.",
        kw_only=True,
    )
    bff_sandbox_scratch_max_files: int = _setting(
        10_000,
        "BFF_SANDBOX_SCRATCH_MAX_FILES",
        "Experimental: files, folders and links one sandboxed-process call may create in its scratch folder (default 10000).",
        kw_only=True,
    )
    bff_sandbox_import_paths: Optional[str] = _setting(
        None,
        "BFF_SANDBOX_IMPORT_PATHS",
        "Experimental: JSON list of absolute folders holding release code for sandboxed-process children. They are importable only after the fork server is confined, never in the worker. Set by the live microapp manager.",
        kw_only=True,
    )
    bff_sandbox_policy: Optional[str] = _setting(
        None,
        "BFF_SANDBOX_POLICY",
        "Experimental: JSON access granted to sandboxed-process BFF children (read_paths, write_paths, environment, tcp_connect_ports). Set by the deployment, never by an app.",
        kw_only=True,
    )
    bff_cache_revalidation: bool = _setting(
        True,
        "BFF_CACHE_REVALIDATION",
        "Revalidate cached BFF registry and application-graph freshness before reuse (default true). Disable only for immutable code; restart after changes. Execution source verification and request/result protections remain enabled.",
        kw_only=True,
    )
    bff_prebuilt_manifest: Optional[str] = _setting(
        None,
        "PYTINCTURE_BFF_PREBUILT_MANIFEST",
        "Private deployment-owned BFF parse manifest. Source digests are verified before reuse; never accept a client-supplied artifact.",
        kw_only=True,
    )
    bff_async_execution_mode: str = _setting(
        "event-loop",
        "BFF_ASYNC_EXECUTION_MODE",
        "Trusted async BFF stage mode: event-loop or worker-thread.",
    )
    bff_isolated_max_concurrency: int = _setting(
        8,
        "BFF_ISOLATED_MAX_CONCURRENCY",
        "Concurrent optional isolated BFF child processes per worker.",
    )
    bff_isolated_max_per_user: int = _setting(
        4,
        "BFF_ISOLATED_MAX_PER_USER",
        "Concurrent optional isolated BFF child processes per stable authenticated identity. Multiple sessions share this allowance.",
    )
    bff_isolated_cpu_seconds: float = _setting(
        30.0,
        "BFF_ISOLATED_CPU_SECONDS",
        "CPU-time limit for one optional isolated BFF child.",
    )
    bff_isolated_memory_bytes: int = _setting(
        1024 * 1024 * 1024,
        "BFF_ISOLATED_MEMORY_BYTES",
        "Address-space limit for one optional isolated BFF child.",
    )
    bff_stream_max_seconds: float = _setting(
        300.0, "BFF_STREAM_MAX_SECONDS", "Maximum BFF stream duration."
    )
    bff_stream_max_bytes: int = _setting(
        50 * 1024 * 1024, "BFF_STREAM_MAX_BYTES", "Maximum BFF stream bytes."
    )
    bff_stream_max_items: int = _setting(
        1_000_000, "BFF_STREAM_MAX_ITEMS", "Maximum BFF stream items."
    )
    bff_stream_idle_timeout_seconds: float = _setting(
        30.0, "BFF_STREAM_IDLE_TIMEOUT_SECONDS", "Maximum wait between stream items."
    )
    bff_stream_write_timeout_seconds: float = _setting(
        30.0,
        "BFF_STREAM_WRITE_TIMEOUT_SECONDS",
        "Maximum blocked write time for each BFF stream frame.",
    )
    appcode_max_files: int = _setting(
        512, "APPCODE_MAX_FILES", "Maximum files in one browser archive."
    )
    appcode_max_file_bytes: int = _setting(
        4 * 1024 * 1024, "APPCODE_MAX_FILE_BYTES", "Maximum source file size in an archive."
    )
    appcode_max_total_bytes: int = _setting(
        32 * 1024 * 1024, "APPCODE_MAX_TOTAL_BYTES", "Maximum aggregate source bytes per archive."
    )
    appcode_cache_entries: int = _setting(
        16, "APPCODE_CACHE_ENTRIES", "Per-worker bounded browser archive cache entries."
    )
    appcode_cache_max_bytes: int = _setting(
        128 * 1024 * 1024,
        "APPCODE_CACHE_MAX_BYTES",
        "Aggregate byte limit for the per-worker browser archive cache.",
    )
    appcode_cache_validation_timeout_seconds: float = _setting(
        2.0,
        "APPCODE_CACHE_VALIDATION_TIMEOUT_SECONDS",
        "Maximum warm archive cache validation time.",
    )
    bff_application_graph_cache_entries: int = _setting(
        128,
        "BFF_APPLICATION_GRAPH_CACHE_ENTRIES",
        "Per-worker cached application BFF membership graphs.",
    )
    bff_application_graph_max_directories: int = _setting(
        2048,
        "BFF_APPLICATION_GRAPH_MAX_DIRECTORIES",
        "Maximum directories examined for one application BFF graph.",
    )
    bff_application_graph_max_scanned_files: int = _setting(
        51200,
        "BFF_APPLICATION_GRAPH_MAX_SCANNED_FILES",
        "Maximum files examined by browser-file globs for one BFF graph.",
    )
    appcode_build_max_concurrency: int = _setting(
        2, "APPCODE_BUILD_MAX_CONCURRENCY", "Concurrent archive builds per worker."
    )
    appcode_build_queue_timeout_seconds: float = _setting(
        1.0, "APPCODE_BUILD_QUEUE_TIMEOUT_SECONDS", "Maximum archive build admission wait."
    )
    appcode_download_max_concurrency: int = _setting(
        32,
        "APPCODE_DOWNLOAD_MAX_CONCURRENCY",
        "Concurrent appcode responses per worker.",
    )
    appcode_download_max_concurrency_per_peer: int = _setting(
        8,
        "APPCODE_DOWNLOAD_MAX_CONCURRENCY_PER_PEER",
        "Concurrent appcode responses per peer/application and worker.",
    )
    appcode_download_max_queue: int = _setting(
        64,
        "APPCODE_DOWNLOAD_MAX_QUEUE",
        "Maximum queued appcode responses per worker.",
    )
    appcode_download_queue_timeout_seconds: float = _setting(
        1.0,
        "APPCODE_DOWNLOAD_QUEUE_TIMEOUT_SECONDS",
        "Maximum appcode response admission wait.",
    )
    appcode_download_max_seconds: float = _setting(
        300.0,
        "APPCODE_DOWNLOAD_MAX_SECONDS",
        "Maximum total duration of one appcode response.",
    )
    appcode_download_write_timeout_seconds: float = _setting(
        30.0,
        "APPCODE_DOWNLOAD_WRITE_TIMEOUT_SECONDS",
        "Maximum blocked write time for each appcode response frame.",
    )
    appcode_prebuilt_directory: Optional[str] = _setting(
        None,
        "PYTINCTURE_APPCODE_PREBUILT_DIRECTORY",
        "Optional directory containing deployment-built <application>.pyt archives.",
    )
    require_prebuilt_appcode: bool = _setting(
        False,
        "PYTINCTURE_REQUIRE_PREBUILT_APPCODE",
        "Require a deployment-built archive instead of dynamic browser packaging.",
    )
    public_asset_authorization_cache_entries: int = _setting(
        128,
        "PYTINCTURE_PUBLIC_ASSET_AUTHORIZATION_CACHE_ENTRIES",
        "Per-worker public-asset authorization cache entries.",
    )
    public_asset_max_bytes: int = _setting(
        64 * 1024 * 1024,
        "PYTINCTURE_PUBLIC_ASSET_MAX_BYTES",
        "Maximum bytes in one directly served public asset.",
    )
    public_asset_max_concurrency: int = _setting(
        128,
        "PYTINCTURE_PUBLIC_ASSET_MAX_CONCURRENCY",
        "Concurrent public-asset responses per worker.",
    )
    public_asset_max_concurrency_per_peer: int = _setting(
        64,
        "PYTINCTURE_PUBLIC_ASSET_MAX_CONCURRENCY_PER_PEER",
        "Concurrent public-asset responses per peer/application and worker.",
    )
    public_asset_max_queue: int = _setting(
        256,
        "PYTINCTURE_PUBLIC_ASSET_MAX_QUEUE",
        "Maximum queued public-asset responses per worker.",
    )
    public_asset_queue_timeout_seconds: float = _setting(
        1.0,
        "PYTINCTURE_PUBLIC_ASSET_QUEUE_TIMEOUT_SECONDS",
        "Maximum public-asset admission wait.",
    )
    public_asset_rate_limit_attempts: int = _setting(
        60000,
        "PYTINCTURE_PUBLIC_ASSET_RATE_LIMIT_ATTEMPTS",
        "Public-asset requests allowed per peer/application window and worker.",
    )
    public_asset_rate_limit_window_seconds: int = _setting(
        60,
        "PYTINCTURE_PUBLIC_ASSET_RATE_LIMIT_WINDOW_SECONDS",
        "Public-asset request rate-limit window.",
    )
    public_asset_max_seconds: float = _setting(
        300.0,
        "PYTINCTURE_PUBLIC_ASSET_MAX_SECONDS",
        "Maximum total duration of one public-asset response.",
    )
    public_asset_write_timeout_seconds: float = _setting(
        30.0,
        "PYTINCTURE_PUBLIC_ASSET_WRITE_TIMEOUT_SECONDS",
        "Maximum blocked write time for each public-asset frame.",
    )
    dev_wheel_version: str = _setting(
        "99.99.99",
        "PYTINCTURE_DEV_WHEEL_VERSION",
        "Explicit development widget-wheel fallback version.",
    )
    public_widget_wheel_max_bytes: int = _setting(
        64 * 1024 * 1024,
        "PYTINCTURE_WIDGET_WHEEL_MAX_BYTES",
        "Maximum bytes in one backend-served widget wheel.",
    )
    public_widget_wheel_digest_cache_entries: int = _setting(
        32,
        "PYTINCTURE_WIDGET_WHEEL_DIGEST_CACHE_ENTRIES",
        "Per-worker verified widget-wheel digest cache entries.",
    )
    public_widget_wheel_max_concurrency: int = _setting(
        4,
        "PYTINCTURE_WIDGET_WHEEL_MAX_CONCURRENCY",
        "Concurrent backend widget-wheel responses per worker.",
    )
    public_widget_wheel_max_queue: int = _setting(
        8,
        "PYTINCTURE_WIDGET_WHEEL_MAX_QUEUE",
        "Maximum queued backend widget-wheel responses per worker.",
    )
    public_widget_wheel_queue_timeout_seconds: float = _setting(
        1.0,
        "PYTINCTURE_WIDGET_WHEEL_QUEUE_TIMEOUT_SECONDS",
        "Maximum widget-wheel response admission wait.",
    )
    public_widget_wheel_rate_limit_attempts: int = _setting(
        120,
        "PYTINCTURE_WIDGET_WHEEL_RATE_LIMIT_ATTEMPTS",
        "Widget-wheel requests allowed per peer/application window and worker.",
    )
    public_widget_wheel_rate_limit_window_seconds: int = _setting(
        60,
        "PYTINCTURE_WIDGET_WHEEL_RATE_LIMIT_WINDOW_SECONDS",
        "Widget-wheel request rate-limit window.",
    )
    widget_trust_policy: Optional[str] = _setting(
        None,
        "PYTINCTURE_WIDGET_TRUST_POLICY",
        "Optional deployment-owned widget distribution/version/asset-hash policy JSON or path.",
        repr=False,
    )
    widget_public_index_allowlist: tuple[str, ...] = _setting(
        (),
        "PYTINCTURE_WIDGET_PUBLIC_INDEX_ALLOWLIST",
        "Exact widget name==version specs allowed to use PyPI after backend wheels.",
    )
    remote_store_timeout_seconds: float = _setting(
        2.0, "REMOTE_STORE_TIMEOUT_SECONDS", "Optional remote-store HTTP deadline."
    )
    remote_store_failure_threshold: int = _setting(
        3, "REMOTE_STORE_FAILURE_THRESHOLD", "Failures before opening the store circuit."
    )
    remote_store_cooldown_seconds: float = _setting(
        15.0, "REMOTE_STORE_COOLDOWN_SECONDS", "Open-circuit cooldown."
    )
    remote_store_max_concurrency: int = _setting(
        8,
        "REMOTE_STORE_MAX_CONCURRENCY",
        "Concurrent optional shared-store operations per worker.",
    )
    remote_store_max_queue: int = _setting(
        16,
        "REMOTE_STORE_MAX_QUEUE",
        "Maximum queued optional shared-store operations per worker.",
    )
    remote_store_queue_timeout_seconds: float = _setting(
        1.0,
        "REMOTE_STORE_QUEUE_TIMEOUT_SECONDS",
        "Maximum optional shared-store admission wait.",
    )
    readiness_cache_ttl_seconds: float = _setting(
        1.0,
        "READINESS_CACHE_TTL_SECONDS",
        "Short per-worker readiness result cache lifetime.",
    )
    enable_bff_replay_tokens: bool = _setting(
        False, "ENABLE_BFF_REPLAY_TOKENS", "Enable one-time BFF request proofs."
    )
    bff_replay_token_batch_size: int = _setting(
        12, "BFF_REPLAY_TOKEN_BATCH_SIZE", "Proofs issued per refill."
    )
    bff_replay_token_low_watermark: int = _setting(
        3, "BFF_REPLAY_TOKEN_LOW_WATERMARK", "Proof-pool refill threshold."
    )
    bff_replay_token_ttl_seconds: int = _setting(
        300, "BFF_REPLAY_TOKEN_TTL_SECONDS", "Unused proof lifetime."
    )
    bff_replay_issue_session_limit: int = _setting(
        30,
        "BFF_REPLAY_ISSUE_SESSION_LIMIT",
        "Replay-proof refill requests allowed per session and window.",
    )
    bff_replay_issue_peer_limit: int = _setting(
        120,
        "BFF_REPLAY_ISSUE_PEER_LIMIT",
        "Replay-proof refill requests allowed per network peer and window.",
    )
    bff_replay_issue_worker_limit: int = _setting(
        1000,
        "BFF_REPLAY_ISSUE_WORKER_LIMIT",
        "Replay-proof refill requests allowed per worker and window.",
    )
    bff_replay_issue_window_seconds: int = _setting(
        60,
        "BFF_REPLAY_ISSUE_WINDOW_SECONDS",
        "Replay-proof refill quota window in seconds.",
    )
    bff_replay_local_max_tokens: int = _setting(
        10000,
        "BFF_REPLAY_LOCAL_MAX_TOKENS",
        "Maximum outstanding replay proofs retained by one worker.",
    )
    bff_replay_local_max_tokens_per_session: int = _setting(
        512,
        "BFF_REPLAY_LOCAL_MAX_TOKENS_PER_SESSION",
        "Maximum outstanding replay proofs retained for one session.",
    )
    bff_replay_require_shared_store: bool = _setting(
        False,
        "BFF_REPLAY_REQUIRE_SHARED_STORE",
        "Require an atomic store shared by every worker for strict single use.",
    )
    use_redis_instance: bool = _setting(False, "USE_REDIS_INSTANCE", "Use Upstash shared state.")
    redis_url: str = _setting(
        "",
        "REDIS_UPSTASH_INSTANCE_URL",
        "Optional Upstash Redis URL; HTTPS is required except for literal "
        "loopback development IPs.",
    )
    redis_token: str = _setting(
        "", "REDIS_UPSTASH_INSTANCE_TOKEN", "Upstash Redis token.", repr=False
    )
    enable_mcp: bool = _setting(False, "ENABLE_MCP", "Enable the MCP mount.")
    mcp_tools: str = _setting("[]", "MCP_TOOLS", "Explicit MCP-to-BFF tool mappings.")
    mcp_allowed_hosts: tuple[str, ...] = _setting(
        (), "MCP_ALLOWED_HOSTS", "Exact Host values accepted by the MCP transport."
    )
    mcp_allowed_origins: tuple[str, ...] = _setting(
        (), "MCP_ALLOWED_ORIGINS", "Exact Origin values accepted by the MCP transport."
    )
    mcp_jwt_jwks_uri: str = _setting("", "MCP_JWT_JWKS_URI", "HTTPS JWT JWKS endpoint.")
    mcp_jwt_public_key: str = field(
        default="", repr=False, metadata={"env": "MCP_JWT_PUBLIC_KEY", "description": "JWT public key."}
    )
    mcp_jwt_issuer: str = _setting("", "MCP_JWT_ISSUER", "Required JWT issuer.")
    mcp_jwt_audience: str = _setting("", "MCP_JWT_AUDIENCE", "Required JWT audience.")
    mcp_jwt_algorithm: str = _setting("", "MCP_JWT_ALGORITHM", "Optional JWT algorithm.")
    mcp_allow_legacy_timeless_tokens: bool = _setting(
        False,
        "MCP_ALLOW_LEGACY_TIMELESS_TOKENS",
        "Allow legacy MCP JWTs without exp/iat claims.",
    )
    mcp_jwt_clock_skew_seconds: float = _setting(
        60.0,
        "MCP_JWT_CLOCK_SKEW_SECONDS",
        "MCP JWT clock-skew allowance.",
    )
    mcp_jwt_max_token_age_seconds: float = _setting(
        86400.0,
        "MCP_JWT_MAX_TOKEN_AGE_SECONDS",
        "Maximum MCP JWT age since iat.",
    )
    mcp_jwt_max_token_lifetime_seconds: float = _setting(
        86400.0,
        "MCP_JWT_MAX_TOKEN_LIFETIME_SECONDS",
        "Maximum MCP JWT exp-to-iat lifetime.",
    )
    trusted_proxy_headers: bool = _setting(
        False, "PYTINCTURE_TRUST_PROXY_HEADERS", "Trust forwarded host/protocol headers."
    )
    allow_development_auth_origin: bool = _setting(
        False,
        "PYTINCTURE_ALLOW_DEVELOPMENT_AUTH_ORIGIN",
        "Allow request-derived authentication origins in loopback-only development.",
    )
    log_level: str = _setting(
        "INFO", "PYTINCTURE_LOG_LEVEL", "Structured application log level."
    )
    environment: Mapping[str, str] = field(default_factory=dict, repr=False, compare=False)

    def __post_init__(self):
        if self.delivery_mode not in {"legacy-package", "portable-bundle"}:
            raise ValueError("delivery_mode must be legacy-package or portable-bundle")
        if self.allow_runtime_selection and (self.canonical_origin or self.require_readonly_modules_path):
            raise ValueError("allow_runtime_selection is development/testing only; disable it with production origin or read-only module settings")
        if not isinstance(self.browser_runtime, str) or self.browser_runtime not in {"pyodide", "micropython"}:
            raise ValueError("browser_runtime must be pyodide or micropython")
        for name in (
            "enable_service_worker", "allow_runtime_selection",
            "browser_allow_blob_frames",
            "allow_camera", "allow_microphone", "allow_geolocation", "allow_payment",
            "bff_cache_revalidation",
        ):
            if not isinstance(getattr(self, name), bool):
                raise ValueError(f"{name} must be a boolean")
        object.__setattr__(
            self,
            "environment",
            MappingProxyType(
                {str(key): str(value) for key, value in self.environment.items()}
            ),
        )
        for name in (
            "cors_allowed_origins",
            "browser_connect_origins", "browser_script_origins", "browser_style_origins", "browser_font_origins",
            "browser_frame_origins",
            "allowed_hosts",
            "previous_session_secrets",
            "widget_public_index_allowlist",
            "mcp_allowed_hosts",
            "mcp_allowed_origins",
        ):
            object.__setattr__(self, name, tuple(getattr(self, name)))

        modules_path = str(Path(self.modules_path).expanduser().resolve())
        object.__setattr__(self, "modules_path", modules_path)
        if not Path(modules_path).is_dir():
            raise ValueError(f"modules_path is not a directory: {modules_path}")
        if (
            self.require_readonly_modules_path
            and modules_path_appears_writable(modules_path)
        ):
            raise ValueError(
                "modules_path is writable by the effective service account; "
                "disable require_readonly_modules_path for development or mount "
                "the production application root read-only"
            )

        object.__setattr__(
            self,
            "application_admission",
            canonical_application_admission(self.application_admission),
        )
        object.__setattr__(
            self,
            "bff_limit_ceilings",
            canonical_limit_ceilings(self.bff_limit_ceilings),
        )
        object.__setattr__(
            self,
            "browser_connect_origins",
            canonical_browser_connect_origins(self.browser_connect_origins),
        )
        for kind in ("script", "style", "font", "frame"):
            name = f"browser_{kind}_origins"
            origins = canonical_browser_connect_origins(getattr(self, name))
            if any(not origin.startswith("https://") for origin in origins):
                raise ValueError(f"{name} requires exact HTTPS origins")
            object.__setattr__(self, name, origins)
        object.__setattr__(
            self,
            "widget_public_index_allowlist",
            canonical_widget_public_index_specs(
                self.widget_public_index_allowlist
            ),
        )

        if self.default_application is not None:
            candidate = str(self.default_application).strip()
            validate_application_name(candidate)
            object.__setattr__(self, "default_application", candidate)

        if self.favicon_folder is not None:
            favicon_path = Path(self.favicon_folder).expanduser()
            if not favicon_path.is_absolute():
                favicon_path = Path(modules_path) / favicon_path
            favicon_path = favicon_path.resolve()
            if not favicon_path.exists():
                raise ValueError(f"favicon_folder does not exist: {favicon_path}")
            object.__setattr__(self, "favicon_folder", str(favicon_path))

        if self.appcode_prebuilt_directory is not None:
            prebuilt_path = Path(self.appcode_prebuilt_directory).expanduser()
            if not prebuilt_path.is_absolute():
                prebuilt_path = Path(modules_path) / prebuilt_path
            prebuilt_path = prebuilt_path.resolve()
            if not prebuilt_path.is_dir():
                raise ValueError(
                    "appcode_prebuilt_directory is not a directory: "
                    f"{prebuilt_path}"
                )
            object.__setattr__(
                self, "appcode_prebuilt_directory", str(prebuilt_path)
            )
        if self.require_prebuilt_appcode and not self.appcode_prebuilt_directory:
            raise ValueError(
                "require_prebuilt_appcode requires appcode_prebuilt_directory"
            )
        if self.require_prebuilt_appcode and self.enable_bff_replay_tokens:
            raise ValueError(
                "required prebuilt appcode is incompatible with session-specific "
                "BFF replay clients"
            )

        if self.session_max_age_seconds <= 0 or self.session_absolute_max_age_seconds <= 0:
            raise ValueError("session lifetime values must be greater than zero")
        if self.session_absolute_max_age_seconds < self.session_max_age_seconds:
            raise ValueError("absolute session lifetime cannot be shorter than idle lifetime")
        if self.session_same_site.lower() not in {"lax", "strict", "none"}:
            raise ValueError("session_same_site must be lax, strict, or none")
        object.__setattr__(self, "session_same_site", self.session_same_site.lower())
        if self.session_same_site == "none" and self.session_https_only is False:
            raise ValueError("session_same_site='none' requires session_https_only=true")
        object.__setattr__(self, "cookie_namespace", validate_cookie_namespace(self.cookie_namespace))
        if self.max_request_body_bytes <= 0:
            raise ValueError("max_request_body_bytes must be greater than zero")
        tls_hybrid = (self.tls_hybrid or "").strip().lower() or None
        if tls_hybrid not in (None, "prefer", "require"):
            raise ValueError("PYTINCTURE_TLS_HYBRID must be prefer or require (or unset)")
        object.__setattr__(self, "tls_hybrid", tls_hybrid)
        if self.saml_transaction_ttl_seconds <= 0:
            raise ValueError("saml_transaction_ttl_seconds must be greater than zero")
        if self.saml_response_max_bytes <= 0:
            raise ValueError("saml_response_max_bytes must be greater than zero")
        if self.enable_saml_auth and self.saml_response_max_bytes > self.max_request_body_bytes:
            raise ValueError("saml_response_max_bytes cannot exceed max_request_body_bytes")
        upload_ceiling = parse_limit_ceilings(self.bff_limit_ceilings).get("request_max_bytes")
        if upload_ceiling is not None and upload_ceiling > self.max_request_body_bytes:
            # The body middleware refuses anything larger before routing.
            raise ValueError("bff_limit_ceilings request_max_bytes cannot exceed max_request_body_bytes")
        if min(
            self.saml_acs_rate_limit_attempts,
            self.saml_acs_rate_limit_window_seconds,
        ) <= 0:
            raise ValueError("SAML ACS rate-limit values must be greater than zero")
        if min(
            self.saml_public_rate_limit_attempts,
            self.saml_public_rate_limit_window_seconds,
        ) <= 0:
            raise ValueError("SAML public rate-limit values must be greater than zero")
        positive_limits = (
            self.session_max_claim_count,
            self.session_max_identity_bytes,
            self.session_max_cookie_bytes,
            self.auth_request_ingress_max_concurrency,
            self.auth_request_ingress_max_concurrency_per_peer,
            self.auth_request_ingress_queue_timeout_seconds,
            self.auth_request_ingress_total_timeout_seconds,
            self.auth_request_ingress_idle_timeout_seconds,
            self.browser_log_max_bytes,
            self.browser_log_rate_limit_attempts,
            self.browser_log_rate_limit_window_seconds,
            self.login_rate_limit_attempts,
            self.login_rate_limit_window_seconds,
            self.login_email_max_chars,
            self.login_password_max_chars,
            self.login_csrf_ttl_seconds,
            self.oauth_initiation_rate_limit_attempts,
            self.oauth_callback_rate_limit_attempts,
            self.oauth_rate_limit_window_seconds,
            self.oauth_exchange_max_concurrency,
            self.oauth_exchange_queue_timeout_seconds,
            self.oauth_exchange_timeout_seconds,
            self.oauth_connect_timeout_seconds,
            self.oauth_read_timeout_seconds,
            self.oauth_write_timeout_seconds,
            self.oauth_pool_timeout_seconds,
            self.password_hash_max_concurrency,
            self.password_hash_queue_timeout_seconds,
            self.password_hash_timeout_seconds,
            self.bff_call_timeout_seconds,
            self.bff_max_concurrency,
            self.bff_queue_timeout_seconds,
            self.bff_request_ingress_timeout_seconds,
            self.bff_request_ingress_max_concurrency,
            self.bff_request_ingress_max_concurrency_per_peer,
            self.bff_request_ingress_queue_timeout_seconds,
            self.bff_request_max_bytes,
            self.bff_request_max_depth,
            self.bff_request_max_items,
            self.bff_result_max_bytes,
            self.bff_result_max_depth,
            self.bff_result_max_items,
            self.bff_isolated_max_concurrency,
            self.bff_isolated_max_per_user,
            self.bff_isolated_cpu_seconds,
            self.bff_isolated_memory_bytes,
            self.bff_stream_max_seconds,
            self.bff_stream_max_bytes,
            self.bff_stream_max_items,
            self.bff_stream_idle_timeout_seconds,
            self.bff_stream_write_timeout_seconds,
            self.appcode_max_files,
            self.appcode_max_file_bytes,
            self.appcode_max_total_bytes,
            self.appcode_cache_entries,
            self.appcode_cache_max_bytes,
            self.appcode_cache_validation_timeout_seconds,
            self.bff_application_graph_cache_entries,
            self.bff_application_graph_max_directories,
            self.bff_application_graph_max_scanned_files,
            self.appcode_build_max_concurrency,
            self.appcode_build_queue_timeout_seconds,
            self.appcode_download_max_concurrency,
            self.appcode_download_max_concurrency_per_peer,
            self.appcode_download_queue_timeout_seconds,
            self.appcode_download_max_seconds,
            self.appcode_download_write_timeout_seconds,
            self.public_asset_authorization_cache_entries,
            self.public_asset_max_bytes,
            self.public_asset_max_concurrency,
            self.public_asset_max_concurrency_per_peer,
            self.public_asset_queue_timeout_seconds,
            self.public_asset_rate_limit_attempts,
            self.public_asset_rate_limit_window_seconds,
            self.public_asset_max_seconds,
            self.public_asset_write_timeout_seconds,
            self.public_widget_wheel_max_bytes,
            self.public_widget_wheel_digest_cache_entries,
            self.public_widget_wheel_max_concurrency,
            self.public_widget_wheel_queue_timeout_seconds,
            self.public_widget_wheel_rate_limit_attempts,
            self.public_widget_wheel_rate_limit_window_seconds,
            self.saml_validation_max_concurrency,
            self.saml_validation_queue_timeout_seconds,
            self.saml_validation_timeout_seconds,
            self.saml_public_max_concurrency,
            self.saml_public_queue_timeout_seconds,
            self.saml_public_timeout_seconds,
            self.saml_metadata_cache_entries,
            self.remote_store_timeout_seconds,
            self.remote_store_failure_threshold,
            self.remote_store_cooldown_seconds,
            self.remote_store_max_concurrency,
            self.remote_store_queue_timeout_seconds,
            self.readiness_cache_ttl_seconds,
            self.mcp_jwt_max_token_age_seconds,
            self.mcp_jwt_max_token_lifetime_seconds,
        )
        floating_limits = (
            self.saml_validation_queue_timeout_seconds,
            self.saml_validation_timeout_seconds,
            self.saml_public_queue_timeout_seconds,
            self.saml_public_timeout_seconds,
            self.auth_request_ingress_queue_timeout_seconds,
            self.auth_request_ingress_total_timeout_seconds,
            self.auth_request_ingress_idle_timeout_seconds,
            self.password_hash_queue_timeout_seconds,
            self.password_hash_timeout_seconds,
            self.oauth_exchange_queue_timeout_seconds,
            self.oauth_exchange_timeout_seconds,
            self.oauth_connect_timeout_seconds,
            self.oauth_read_timeout_seconds,
            self.oauth_write_timeout_seconds,
            self.oauth_pool_timeout_seconds,
            self.bff_call_timeout_seconds,
            self.bff_queue_timeout_seconds,
            self.bff_request_ingress_timeout_seconds,
            self.bff_request_ingress_queue_timeout_seconds,
            self.bff_isolated_cpu_seconds,
            self.bff_stream_max_seconds,
            self.bff_stream_idle_timeout_seconds,
            self.bff_stream_write_timeout_seconds,
            self.appcode_cache_validation_timeout_seconds,
            self.appcode_build_queue_timeout_seconds,
            self.appcode_download_queue_timeout_seconds,
            self.appcode_download_max_seconds,
            self.appcode_download_write_timeout_seconds,
            self.public_asset_queue_timeout_seconds,
            self.public_asset_max_seconds,
            self.public_asset_write_timeout_seconds,
            self.public_widget_wheel_queue_timeout_seconds,
            self.remote_store_timeout_seconds,
            self.remote_store_cooldown_seconds,
            self.remote_store_queue_timeout_seconds,
            self.readiness_cache_ttl_seconds,
            self.mcp_jwt_clock_skew_seconds,
            self.mcp_jwt_max_token_age_seconds,
            self.mcp_jwt_max_token_lifetime_seconds,
        )
        if not all(math.isfinite(value) for value in floating_limits):
            raise ValueError("floating-point resource limits must be finite")
        if min(positive_limits) <= 0:
            raise ValueError("resource limits must be greater than zero")
        if self.bff_max_queue < 0:
            raise ValueError("bff_max_queue cannot be negative")
        if self.bff_request_ingress_max_queue < 0:
            raise ValueError("bff_request_ingress_max_queue cannot be negative")
        if self.appcode_download_max_queue < 0:
            raise ValueError("appcode_download_max_queue cannot be negative")
        if (
            self.appcode_download_max_concurrency_per_peer
            > self.appcode_download_max_concurrency
        ):
            raise ValueError(
                "appcode_download_max_concurrency_per_peer cannot exceed "
                "appcode_download_max_concurrency"
            )
        if (
            self.bff_request_ingress_max_concurrency_per_peer
            > self.bff_request_ingress_max_concurrency
        ):
            raise ValueError(
                "bff_request_ingress_max_concurrency_per_peer cannot exceed "
                "bff_request_ingress_max_concurrency"
            )
        if self.auth_request_ingress_max_queue < 0:
            raise ValueError("auth_request_ingress_max_queue cannot be negative")
        if (
            self.auth_request_ingress_max_concurrency_per_peer
            > self.auth_request_ingress_max_concurrency
        ):
            raise ValueError(
                "auth_request_ingress_max_concurrency_per_peer cannot exceed "
                "auth_request_ingress_max_concurrency"
            )
        if self.oauth_exchange_max_queue < 0:
            raise ValueError("oauth_exchange_max_queue cannot be negative")
        if self.public_asset_max_queue < 0:
            raise ValueError("public_asset_max_queue cannot be negative")
        if self.public_widget_wheel_max_queue < 0:
            raise ValueError("public_widget_wheel_max_queue cannot be negative")
        if self.saml_validation_max_queue < 0:
            raise ValueError("saml_validation_max_queue cannot be negative")
        if self.saml_public_max_queue < 0:
            raise ValueError("saml_public_max_queue cannot be negative")
        if self.remote_store_max_queue < 0:
            raise ValueError("remote_store_max_queue cannot be negative")
        if self.mcp_jwt_clock_skew_seconds < 0:
            raise ValueError("mcp_jwt_clock_skew_seconds cannot be negative")
        docs_mode = self.api_docs_mode.strip().lower()
        if docs_mode not in {"public", "authenticated", "disabled"}:
            raise ValueError(
                "api_docs_mode must be public, authenticated, or disabled"
            )
        object.__setattr__(self, "api_docs_mode", docs_mode)
        docs_scope = self.api_docs_scope.strip().lower()
        if docs_scope not in {"all", "public"}:
            raise ValueError("api_docs_scope must be all or public")
        object.__setattr__(self, "api_docs_scope", docs_scope)
        if self.require_public_bff_token and not (
            self.enable_bff_api_tokens and (
                self.enable_user_login or self.enable_google_auth
                or self.enable_microsoft_auth or self.enable_saml_auth
            )
        ):
            raise ValueError("require_public_bff_token requires enable_bff_api_tokens and a login provider")
        diagnostic_details_mode = self.diagnostic_details_mode.strip().lower()
        if diagnostic_details_mode not in {"public", "minimal", "operator"}:
            raise ValueError(
                "diagnostic_details_mode must be public, minimal, or operator"
            )
        if diagnostic_details_mode == "operator" and (
            len(self.diagnostic_operator_token) < 32
            or len(set(self.diagnostic_operator_token)) < 8
        ):
            raise ValueError(
                "operator diagnostic details require a strong "
                "diagnostic_operator_token"
            )
        object.__setattr__(
            self, "diagnostic_details_mode", diagnostic_details_mode
        )
        execution_mode = self.bff_execution_mode.strip().lower()
        if execution_mode not in {"trusted-thread", "isolated-process", "sandboxed-process"}:
            raise ValueError(
                "bff_execution_mode must be trusted-thread, isolated-process or sandboxed-process"
            )
        if execution_mode == "sandboxed-process" and not self.bff_sandbox_scratch_path:
            raise ValueError("sandboxed-process requires bff_sandbox_scratch_path")
        if self.bff_sandbox_import_paths is not None:
            try:
                import_paths = json.loads(self.bff_sandbox_import_paths)
            except ValueError:
                import_paths = None
            if not isinstance(import_paths, list) or not all(
                    isinstance(path, str) and os.path.isabs(path) for path in import_paths):
                raise ValueError("bff_sandbox_import_paths must be a JSON list of absolute paths")
        for name in ("bff_sandbox_scratch_max_bytes", "bff_sandbox_scratch_max_files"):
            value = getattr(self, name)
            if type(value) is not int or value <= 0:
                raise ValueError(f"{name} must be a positive integer")
        object.__setattr__(self, "bff_execution_mode", execution_mode)
        async_execution_mode = self.bff_async_execution_mode.strip().lower()
        if async_execution_mode not in {"event-loop", "worker-thread"}:
            raise ValueError(
                "bff_async_execution_mode must be event-loop or worker-thread"
            )
        object.__setattr__(
            self, "bff_async_execution_mode", async_execution_mode
        )
        if self.bff_isolated_max_per_user > self.bff_isolated_max_concurrency:
            raise ValueError(
                "bff_isolated_max_per_user cannot exceed isolated concurrency"
            )
        development_widget_version = self.dev_wheel_version.strip()
        try:
            Version(development_widget_version)
        except InvalidVersion as exc:
            raise ValueError(
                "dev_wheel_version must be a valid Python package version"
            ) from exc
        object.__setattr__(self, "dev_wheel_version", development_widget_version)
        try:
            object.__setattr__(
                self,
                "widget_trust_policy",
                canonical_widget_trust_policy(self.widget_trust_policy),
            )
        except ValueError as exc:
            raise ValueError(f"invalid widget_trust_policy: {exc}") from exc
        if not 1 <= self.bff_replay_token_batch_size <= 100:
            raise ValueError("bff_replay_token_batch_size must be between 1 and 100")
        if not 0 <= self.bff_replay_token_low_watermark < self.bff_replay_token_batch_size:
            raise ValueError("bff_replay_token_low_watermark must be below the batch size")
        if not 10 <= self.bff_replay_token_ttl_seconds <= self.session_max_age_seconds:
            raise ValueError("bff_replay_token_ttl_seconds must fit within the session lifetime")
        replay_limits = (
            self.bff_replay_issue_session_limit,
            self.bff_replay_issue_peer_limit,
            self.bff_replay_issue_worker_limit,
            self.bff_replay_issue_window_seconds,
            self.bff_replay_local_max_tokens,
            self.bff_replay_local_max_tokens_per_session,
        )
        if min(replay_limits) <= 0:
            raise ValueError("BFF replay issuance and storage limits must be greater than zero")
        if self.bff_replay_token_batch_size > self.bff_replay_local_max_tokens_per_session:
            raise ValueError("BFF replay batch size cannot exceed the per-session token limit")
        if self.bff_replay_local_max_tokens_per_session > self.bff_replay_local_max_tokens:
            raise ValueError("BFF replay per-session token limit cannot exceed worker capacity")
        if self.bff_replay_require_shared_store and not self.enable_bff_replay_tokens:
            raise ValueError(
                "bff_replay_require_shared_store requires enable_bff_replay_tokens"
            )

        if self.bff_api_client_registry:
            if not self.enable_bff_api_tokens:
                raise ValueError("bff_api_client_registry requires enable_bff_api_tokens")
            registry = Path(self.bff_api_client_registry).expanduser().resolve()
            if registry.is_relative_to(Path(self.modules_path).resolve()):
                raise ValueError("bff_api_client_registry must be outside modules_path")
            object.__setattr__(self, "bff_api_client_registry", str(registry))
            if len(self.session_secret) < 32 or len(set(self.session_secret)) < 8:
                raise ValueError("API client authentication requires a strong session_secret")

        auth_enabled = bool(self.bff_api_client_registry) or any(
            (self.enable_user_login, self.enable_google_auth, self.enable_microsoft_auth, self.enable_saml_auth)
        )
        dev_only = self.enable_user_login and self.enable_dev_email_login and not any(
            (self.enable_google_auth, self.enable_microsoft_auth, self.enable_saml_auth)
        )
        if self.enable_dev_email_login:
            if not self.enable_user_login:
                raise ValueError("enable_dev_email_login requires enable_user_login")
            if any((self.enable_google_auth, self.enable_microsoft_auth, self.enable_saml_auth)):
                raise ValueError(
                    "enable_dev_email_login cannot be combined with production authentication providers"
                )
            if self.trusted_proxy_headers:
                raise ValueError("enable_dev_email_login cannot trust proxy headers")
            if self.allowed_hosts and not all(
                _is_literal_loopback_host(host) for host in self.allowed_hosts
            ):
                raise ValueError(
                    "enable_dev_email_login allows only literal loopback allowed_hosts"
                )
            if self.canonical_origin and not _is_literal_loopback_origin(
                self.canonical_origin
            ):
                raise ValueError(
                    "enable_dev_email_login allows only a literal loopback canonical_origin"
                )
        if auth_enabled and not dev_only and (
            len(self.session_secret) < 32 or len(set(self.session_secret)) < 8
        ):
            raise ValueError("production authentication requires a strong session_secret")
        if self.use_redis_instance and not (self.redis_url and self.redis_token):
            raise ValueError("Redis shared state requires redis_url and redis_token")
        if self.use_redis_instance:
            object.__setattr__(self, "redis_url", validate_redis_url(self.redis_url))
        if self.enable_mcp:
            if not self.mcp_allowed_hosts or not self.mcp_allowed_origins:
                raise ValueError("MCP requires exact allowed hosts and origins")
            if any("*" in value for value in (*self.mcp_allowed_hosts, *self.mcp_allowed_origins)):
                raise ValueError("MCP allowed hosts and origins cannot contain wildcards")
            if bool(self.mcp_jwt_jwks_uri) == bool(self.mcp_jwt_public_key):
                raise ValueError("MCP requires exactly one JWT verification source")
            if self.mcp_jwt_jwks_uri and urlparse(self.mcp_jwt_jwks_uri).scheme != "https":
                raise ValueError("mcp_jwt_jwks_uri must use HTTPS")
            if not self.mcp_jwt_issuer or not self.mcp_jwt_audience:
                raise ValueError("MCP requires a JWT issuer and audience")
        if self.enable_google_auth and not (self.google_client_id and self.google_client_secret):
            raise ValueError("Google authentication requires google_client_id and google_client_secret")
        if self.enable_microsoft_auth and not (
            self.microsoft_client_id
            and self.microsoft_client_secret
            and self.microsoft_tenant_id
        ):
            raise ValueError(
                "Microsoft authentication requires client id, client secret, and tenant id"
            )
        if self.microsoft_tenant_id and not valid_microsoft_tenant_id(
            self.microsoft_tenant_id, allow_multitenant=self.microsoft_allow_multitenant
        ):
            raise ValueError(
                "microsoft_tenant_id must identify one explicit tenant, or organizations "
                "with microsoft_allow_multitenant=true"
            )
        if self.enable_saml_auth:
            if self.saml_providers:
                try:
                    providers = json.loads(self.saml_providers)
                except json.JSONDecodeError as exc:
                    raise ValueError("saml_providers must contain valid JSON") from exc
                if not isinstance(providers, (dict, list)) or not providers:
                    raise ValueError("saml_providers must be a non-empty JSON object or array")
                provider_entries = providers.values() if isinstance(providers, dict) else providers
                for provider in provider_entries:
                    if not isinstance(provider, dict):
                        raise ValueError("each saml_providers entry must be an object")
                    required_values = (
                        provider.get("idp_entity_id")
                        or provider.get("idpEntityId")
                        or self.saml_idp_entity_id,
                        provider.get("idp_sso_url")
                        or provider.get("idpSsoUrl")
                        or self.saml_idp_sso_url,
                        provider.get("idp_x509_cert")
                        or provider.get("idp_cert")
                        or provider.get("idpX509Cert")
                        or self.saml_idp_x509_cert,
                    )
                    if not all(required_values):
                        raise ValueError(
                            "each SAML provider requires an IdP entity id, SSO URL, and certificate"
                        )
            elif not all(
                (self.saml_idp_entity_id, self.saml_idp_sso_url, self.saml_idp_x509_cert)
            ):
                raise ValueError(
                    "SAML authentication requires saml_providers or the default IdP entity, SSO URL, and certificate"
                )
        if any(
            len(secret) < 32 or len(set(secret)) < 8
            for secret in self.previous_session_secrets
        ):
            raise ValueError("previous_session_secrets must contain strong keys")
        for origin in self.cors_allowed_origins:
            if origin != "*" and urlparse(origin).scheme not in {"http", "https"}:
                raise ValueError(f"invalid CORS origin: {origin}")
        if "*" in self.cors_allowed_origins:
            raise ValueError("cors_allowed_origins cannot use '*' with credentialed requests")
        for host in self.allowed_hosts:
            if (
                not host
                or host == "*"
                or "/" in host
                or "://" in host
                or "*" in host[1:]
                or (host.startswith("*") and host != "*" and not host.startswith("*."))
            ):
                raise ValueError(f"invalid allowed host: {host}")
        if self.canonical_origin is not None:
            origin = self.canonical_origin.strip().rstrip("/")
            parsed_origin = urlparse(origin)
            if (
                parsed_origin.scheme not in {"http", "https"}
                or not parsed_origin.netloc
                or not parsed_origin.hostname
                or parsed_origin.username is not None
                or parsed_origin.password is not None
                or parsed_origin.path
                or parsed_origin.params
                or parsed_origin.query
                or parsed_origin.fragment
            ):
                raise ValueError("canonical_origin must be an HTTP(S) origin without a path")
            try:
                parsed_origin.port
            except ValueError as exc:
                raise ValueError("canonical_origin contains an invalid port") from exc
            object.__setattr__(self, "canonical_origin", origin)
            canonical_host = parsed_origin.hostname or ""
            if self.allowed_hosts and not any(
                canonical_host == pattern
                or (
                    pattern.startswith("*.")
                    and canonical_host.endswith(pattern[1:])
                )
                for pattern in self.allowed_hosts
            ):
                raise ValueError("canonical_origin host must be included in allowed_hosts")

        if self.allow_development_auth_origin:
            if not auth_enabled:
                raise ValueError(
                    "allow_development_auth_origin requires an enabled authentication provider"
                )
            if self.session_https_only is not False:
                raise ValueError(
                    "allow_development_auth_origin requires session_https_only=false"
                )
            if self.allowed_hosts or self.canonical_origin:
                raise ValueError(
                    "allow_development_auth_origin cannot be combined with production host/origin settings"
                )
            if self.trusted_proxy_headers:
                raise ValueError(
                    "allow_development_auth_origin cannot trust proxy headers"
                )

        production_auth = bool(
            auth_enabled
            and not dev_only
            and not self.allow_development_auth_origin
        )
        if production_auth:
            if not self.allowed_hosts:
                raise ValueError(
                    "production authentication requires exact allowed_hosts"
                )
            if any("*" in host for host in self.allowed_hosts):
                raise ValueError(
                    "production authentication requires exact allowed_hosts without wildcards"
                )
            if not self.canonical_origin:
                raise ValueError(
                    "production authentication requires canonical_origin"
                )
            if urlparse(self.canonical_origin).scheme != "https":
                raise ValueError(
                    "production authentication requires an HTTPS canonical_origin"
                )
            if self.session_https_only is False:
                raise ValueError(
                    "production authentication requires session_https_only=true"
                )
            if self.session_https_only is None:
                object.__setattr__(self, "session_https_only", True)

        if self.trusted_proxy_headers and (
            not self.allowed_hosts or not self.canonical_origin
        ):
            raise ValueError(
                "trusted_proxy_headers requires allowed_hosts and canonical_origin"
            )
        normalized_log_level = self.log_level.strip().upper()
        if normalized_log_level not in {"DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"}:
            raise ValueError("log_level must be DEBUG, INFO, WARNING, ERROR, or CRITICAL")
        object.__setattr__(self, "log_level", normalized_log_level)

    @classmethod
    def from_env(
        cls,
        environ: Optional[Mapping[str, str]] = None,
        **overrides,
    ) -> "PytinctureConfig":
        source = dict(os.environ if environ is None else environ)
        values = {}
        boolean_fields = {
            "enable_service_worker",
            "bff_cache_revalidation",
            "bff_limits_lower_only",
            "browser_allow_blob_frames",
            "allow_runtime_selection",
            "allow_camera", "allow_microphone", "allow_geolocation", "allow_payment",
            "require_readonly_modules_path",
            "enable_user_login", "enable_dev_email_login", "enable_google_auth",
            "enable_microsoft_auth", "microsoft_allow_multitenant", "enable_saml_auth", "enable_bff_replay_tokens",
            "require_prebuilt_appcode",
            "bff_replay_require_shared_store",
            "use_redis_instance", "enable_mcp", "trusted_proxy_headers",
            "mcp_allow_legacy_timeless_tokens",
            "allow_development_auth_origin", "enable_browser_logs",
            "allow_noauth_browser_logs", "uvicorn_access_log", "enable_bff_api_tokens", "require_public_bff_token",
        }
        integer_fields = {
            "session_max_age_seconds", "session_absolute_max_age_seconds",
            "session_max_claim_count", "session_max_identity_bytes",
            "session_max_cookie_bytes",
            "auth_request_ingress_max_concurrency",
            "auth_request_ingress_max_concurrency_per_peer",
            "auth_request_ingress_max_queue",
            "max_request_body_bytes", "browser_log_max_bytes",
            "browser_log_rate_limit_attempts", "browser_log_rate_limit_window_seconds",
            "bff_stream_max_bytes",
            "bff_replay_token_batch_size", "bff_replay_token_low_watermark",
            "bff_replay_token_ttl_seconds", "bff_replay_issue_session_limit",
            "bff_replay_issue_peer_limit", "bff_replay_issue_worker_limit",
            "bff_replay_issue_window_seconds", "bff_replay_local_max_tokens",
            "bff_replay_local_max_tokens_per_session", "saml_response_max_bytes",
            "saml_acs_rate_limit_attempts", "saml_acs_rate_limit_window_seconds",
            "saml_transaction_ttl_seconds", "saml_validation_max_concurrency",
            "saml_validation_max_queue", "saml_public_rate_limit_attempts",
            "saml_public_rate_limit_window_seconds", "saml_public_max_concurrency",
            "saml_public_max_queue", "saml_metadata_cache_entries",
            "login_rate_limit_attempts", "login_rate_limit_window_seconds",
            "login_email_max_chars", "login_password_max_chars",
            "login_csrf_ttl_seconds",
            "oauth_initiation_rate_limit_attempts",
            "oauth_callback_rate_limit_attempts", "oauth_rate_limit_window_seconds",
            "oauth_exchange_max_concurrency", "oauth_exchange_max_queue",
            "password_hash_max_concurrency", "bff_max_concurrency", "bff_max_queue",
            "bff_request_ingress_max_concurrency",
            "bff_request_ingress_max_concurrency_per_peer",
            "bff_request_ingress_max_queue",
            "bff_request_max_bytes", "bff_request_max_depth", "bff_request_max_items",
            "bff_result_max_bytes", "bff_result_max_depth", "bff_result_max_items",
            "bff_isolated_max_concurrency", "bff_isolated_max_per_user",
            "bff_isolated_memory_bytes",
            "bff_sandbox_scratch_max_bytes", "bff_sandbox_scratch_max_files",
            "bff_stream_max_items", "appcode_max_files", "appcode_max_file_bytes",
            "appcode_max_total_bytes", "appcode_cache_entries",
            "appcode_cache_max_bytes",
            "bff_application_graph_cache_entries",
            "bff_application_graph_max_directories",
            "bff_application_graph_max_scanned_files",
            "appcode_build_max_concurrency",
            "appcode_download_max_concurrency",
            "appcode_download_max_concurrency_per_peer",
            "appcode_download_max_queue",
            "public_asset_authorization_cache_entries",
            "public_asset_max_bytes", "public_asset_max_concurrency",
            "public_asset_max_concurrency_per_peer",
            "public_asset_max_queue", "public_asset_rate_limit_attempts",
            "public_asset_rate_limit_window_seconds",
            "public_widget_wheel_max_bytes",
            "public_widget_wheel_digest_cache_entries",
            "public_widget_wheel_max_concurrency",
            "public_widget_wheel_max_queue",
            "public_widget_wheel_rate_limit_attempts",
            "public_widget_wheel_rate_limit_window_seconds",
            "remote_store_failure_threshold", "remote_store_max_concurrency",
            "remote_store_max_queue",
        }
        float_fields = {
            "password_hash_queue_timeout_seconds", "bff_call_timeout_seconds",
            "password_hash_timeout_seconds",
            "auth_request_ingress_queue_timeout_seconds",
            "auth_request_ingress_total_timeout_seconds",
            "auth_request_ingress_idle_timeout_seconds",
            "oauth_exchange_queue_timeout_seconds", "oauth_exchange_timeout_seconds",
            "oauth_connect_timeout_seconds", "oauth_read_timeout_seconds",
            "oauth_write_timeout_seconds", "oauth_pool_timeout_seconds",
            "bff_queue_timeout_seconds", "bff_request_ingress_timeout_seconds",
            "bff_request_ingress_queue_timeout_seconds",
            "bff_stream_max_seconds",
            "bff_isolated_cpu_seconds",
            "bff_stream_idle_timeout_seconds", "bff_stream_write_timeout_seconds",
            "remote_store_timeout_seconds",
            "remote_store_cooldown_seconds", "remote_store_queue_timeout_seconds",
            "readiness_cache_ttl_seconds", "saml_validation_queue_timeout_seconds",
            "saml_validation_timeout_seconds", "saml_public_queue_timeout_seconds",
            "saml_public_timeout_seconds", "appcode_build_queue_timeout_seconds",
            "appcode_download_queue_timeout_seconds",
            "appcode_download_max_seconds",
            "appcode_download_write_timeout_seconds",
            "appcode_cache_validation_timeout_seconds",
            "public_asset_queue_timeout_seconds", "public_asset_max_seconds",
            "public_asset_write_timeout_seconds",
            "public_widget_wheel_queue_timeout_seconds",
            "mcp_jwt_clock_skew_seconds", "mcp_jwt_max_token_age_seconds",
            "mcp_jwt_max_token_lifetime_seconds",
        }
        tuple_fields = {
            "cors_allowed_origins", "allowed_hosts", "previous_session_secrets",
            "browser_connect_origins", "browser_script_origins", "browser_style_origins", "browser_font_origins",
            "browser_frame_origins",
            "widget_public_index_allowlist",
            "mcp_allowed_hosts", "mcp_allowed_origins",
        }
        for definition in fields(cls):
            env_name = definition.metadata.get("env")
            if not env_name or env_name not in source:
                continue
            raw = source[env_name]
            if definition.name in boolean_fields:
                values[definition.name] = _bool(raw)
            elif definition.name == "session_https_only":
                values[definition.name] = _bool(raw)
            elif definition.name in integer_fields:
                values[definition.name] = int(raw)
            elif definition.name in float_fields:
                values[definition.name] = float(raw)
            elif definition.name in tuple_fields:
                values[definition.name] = (
                    _json_or_csv(raw)
                    if definition.name in {
                        "previous_session_secrets",
                        "browser_connect_origins", "browser_script_origins", "browser_style_origins", "browser_font_origins",
                        "browser_frame_origins",
                        "widget_public_index_allowlist",
                        "mcp_allowed_hosts",
                        "mcp_allowed_origins",
                    }
                    else _csv(raw)
                )
            else:
                values[definition.name] = (
                    None if definition.default is None and raw == "" else raw
                )
        if (
            "saml_transaction_ttl_seconds" not in values
            and source.get("SAML_REQUEST_CACHE_TTL")
        ):
            values["saml_transaction_ttl_seconds"] = int(
                source["SAML_REQUEST_CACHE_TTL"]
            )
        if "session_secret" not in values and source.get("SECRET_KEY"):
            values["session_secret"] = source["SECRET_KEY"]
        values.update(overrides)
        typed_env_names = {
            definition.metadata["env"]
            for definition in fields(cls)
            if "env" in definition.metadata
        }
        values.setdefault(
            "environment",
            {key: value for key, value in source.items() if key not in typed_env_names},
        )
        return cls(**values)

    def to_environ(self) -> dict[str, str]:
        result = {str(key): str(value) for key, value in self.environment.items()}
        for definition in fields(self):
            env_name = definition.metadata.get("env")
            if not env_name:
                continue
            value = getattr(self, definition.name)
            if value is None:
                continue
            if isinstance(value, bool):
                result[env_name] = "true" if value else "false"
            elif isinstance(value, tuple):
                result[env_name] = (
                    ",".join(value)
                    if definition.name in {"cors_allowed_origins", "allowed_hosts"}
                    else json.dumps(list(value))
                )
            else:
                result[env_name] = str(value)
        return result

    @classmethod
    def reference(cls) -> tuple[tuple[str, str, str], ...]:
        return tuple(
            (definition.name, definition.metadata["env"], definition.metadata["description"])
            for definition in fields(cls)
            if "env" in definition.metadata
        )

    @classmethod
    def environment_names(cls) -> frozenset[str]:
        """Return the environment variables owned by the typed model."""

        return frozenset(
            definition.metadata["env"]
            for definition in fields(cls)
            if "env" in definition.metadata
        )


_ACTIVE_CONFIG: ContextVar[Optional[PytinctureConfig]] = ContextVar(
    "pytincture_active_config", default=None
)


def get_active_config() -> Optional[PytinctureConfig]:
    return _ACTIVE_CONFIG.get()


def get_runtime_env(name: str, default: Optional[str] = None) -> Optional[str]:
    config = get_active_config()
    if config is not None:
        return config.to_environ().get(name, default)
    return os.getenv(name, default)


@contextmanager
def configuration_context(config: PytinctureConfig) -> Iterator[None]:
    token = _ACTIVE_CONFIG.set(config)
    try:
        yield
    finally:
        _ACTIVE_CONFIG.reset(token)
