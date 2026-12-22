import asyncio
import base64
import fnmatch
import hashlib
import hmac
import importlib
import inspect
import io
import ipaddress
import json
import logging
import math
import mimetypes
import os as _stdlib_os
import re
import secrets
import sqlite3
import threading
import time
import uuid
import zipfile
from collections import OrderedDict
from dataclasses import dataclass
from datetime import datetime
from email.utils import formatdate
from typing import (
    Any,
    Awaitable,
    Callable,
    Dict,
    List,
    Mapping,
    Optional,
    Set,
    Literal,
)
from urllib.parse import parse_qsl, quote, urlparse, urlsplit, urlunsplit

# FastAPI / Starlette
from fastapi import Depends, FastAPI, HTTPException, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import (
    HTMLResponse,
    JSONResponse,
    RedirectResponse,
    StreamingResponse,
)
from fastapi.staticfiles import StaticFiles
from itsdangerous import (
    BadSignature,
    SignatureExpired,
    TimestampSigner,
    URLSafeTimedSerializer,
)
from markupsafe import escape
from packaging.utils import (
    InvalidWheelFilename,
    canonicalize_name,
    parse_wheel_filename,
)
from packaging.version import InvalidVersion, Version

# Pydantic for JSON validation
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from starlette.concurrency import run_in_threadpool
from starlette.config import Config
from starlette.middleware.trustedhost import TrustedHostMiddleware
from starlette.routing import Match, Route

# Pytincture
from pytincture import __version__, get_modules_path
from pytincture import api_clients
from pytincture.configuration import (
    PytinctureConfig,
    modules_path_appears_writable,
)
from pytincture.backend.auth import (
    SENSITIVE_USER_CLAIM_KEYS,
    allowed_email,
    local_user_claims,
    normalize_roles,
    verify_password,
)
from pytincture.backend.application_admission import (
    identity_is_admitted,
    parse_application_admission,
)
from pytincture.backend.microsoft import (
    microsoft_organizations_client_cls,
    valid_microsoft_organization_identity,
    valid_microsoft_tenant_id,
)
from pytincture.backend.bff import BFFRegistry
from pytincture.backend.bff import build_bff_registry as _build_bff_registry
from pytincture.backend.bff_requests import (
    BFFArguments,
    BFFRequestValidationError,
    parse_bff_body,
    validate_bff_arguments,
)
from pytincture.backend.browser_packages import (
    AppcodeArchiveCache,
    browser_asset_path_is_safe,
    browser_package_files,
    configured_browser_files,
    configured_browser_asset_path_selected,
    create_appcode_archive,
    discover_widgetset,
    local_python_imports,
)
from pytincture.backend.diagnostics import (
    internal_error_payload,
    readiness_report,
    request_correlation_id,
    sanitized_validation_errors,
    structured_log,
)
from pytincture.backend.execution import (
    IsolatedBFFInvocation,
    IsolatedCPULimitExceeded,
    IsolatedExecutionFailed,
    IsolatedExecutionRejected,
    IsolatedExecutionTimeout,
    ProcessIsolatedBFFExecutor,
    SandboxedBFFExecutor,
)
from pytincture.backend.platform_context import (
    _set_platform_permissions,
)
from pytincture.backend.mcp import (
    MCPToolSpec,
    build_jwt_verifier,
    build_streamable_app,
    parse_string_list,
    parse_tool_specs,
    register_bff_tools,
)
from pytincture.backend.limit_overrides import (
    BFFCallLimits,
    LimitPolicy,
    parse_limit_ceilings,
)
from pytincture.backend.limits import (
    AdmissionRejected,
    AsyncAdmissionGate,
    KeyedConcurrencyGate,
)
from pytincture.backend.widget_trust import (
    WidgetTrustPolicyError,
    canonical_widget_trust_policy,
    trusted_widget_manifest,
)
from pytincture.backend.middleware import (
    RequestBodyLimitMiddleware,
    RotatingSessionMiddleware,
)
from pytincture.backend.pages import (
    EntryPointDiscoveryError,
    find_app_favicon as _find_app_favicon_metadata,
)
from pytincture.backend.pages import (
    find_app_string_setting,
    normalize_app_asset_path,
)
from pytincture.backend.pages import (
    find_main_window_subclass as _find_main_window,
)
from pytincture.backend.replay import (
    AtomicReplayStore,
    LocalReplayStore,
    ReplayAdmissionRejected,
    SharedReplayStoreAdapter,
    validate_atomic_replay_store,
)
from pytincture.backend.limit_diagnostics import LimitDetail, LimitViolation, limit_detail
from pytincture.backend.results import (
    BFFResultLimitExceeded,
    encode_bff_result,
    prepare_bff_result,
)
from pytincture.backend.saml import (
    SAMLProviderCatalog,
    SlidingWindowRateLimiter,
    saml_assertion_expirations,
    split_csv,
    validate_authenticated_saml_correlation,
    validate_saml_response_xml,
)
from pytincture.backend.saml import (
    allowed_roles as saml_allowed_roles,
)
from pytincture.backend.saml import (
    normalize_provider as normalize_saml_provider,
)
from pytincture.backend.saml import (
    normalize_provider_id as normalize_saml_provider_id,
)
from pytincture.backend.saml import (
    provider_value as saml_provider_value,
)
from pytincture.backend.safe_paths import (
    SecureFileDigestCache,
    SecureFileHandle,
    UnsafePath,
    canonical_root,
    decode_python_source,
    hash_open_file,
    normalize_relative_path,
    open_contained_file,
    read_contained_file,
    resolve_contained_path,
    stat_contained_file,
    validate_application_name,
)
from pytincture.backend.saml import (
    role_attribute_keys as saml_role_attribute_keys,
)
from pytincture.backend.source_loading import (
    build_dynamic_module_name,
    load_source_module,
)
from pytincture.backend.storage import RedisDict
from pytincture.backend.streaming import (
    BoundedStreamingResponse,
    as_streaming_response,
    declared_content_length,
)
from pytincture.dataclass import (
    add_bff_docs_to_app,
    get_bff_manifest,
    get_parsed_output,
    verify_bff_runtime_export,
)


class _ConfiguredOS:
    """OS facade whose environment belongs only to this backend instance."""

    def __init__(self, values: Mapping[str, str]):
        self._values = dict(values)
        self.environ = self._values

    def getenv(self, key, default=None):
        return self._values.get(key, default)

    def __getattr__(self, name):
        return getattr(_stdlib_os, name)


# Factory-created modules receive an already validated config before execution.
# The compatibility ``pytincture.backend.app:app`` import validates the real
# environment through the exact same model. Factory-backed reads are local to
# this module and cannot expose one app factory's settings to another thread.
try:
    _factory_config = _PYTINCTURE_CONFIG
except NameError:
    _factory_config = None
if _factory_config is None:
    _PYTINCTURE_CONFIG = PytinctureConfig.from_env()
    # Preserve the deprecated raw module's runtime environment compatibility
    # after its startup values have passed typed validation.
    os = _stdlib_os
else:
    _PYTINCTURE_CONFIG = _factory_config
    os = _ConfiguredOS(_PYTINCTURE_CONFIG.to_environ())

# ========================
#  FASTAPI SETUP
# ========================

API_DOCS_MODE = os.getenv("PYTINCTURE_API_DOCS_MODE", "public").strip().lower()
if API_DOCS_MODE not in {"public", "authenticated", "disabled"}:
    raise RuntimeError(
        "PYTINCTURE_API_DOCS_MODE must be public, authenticated, or disabled"
    )
DIAGNOSTIC_DETAILS_MODE = os.getenv(
    "PYTINCTURE_DIAGNOSTIC_DETAILS_MODE", "public"
).strip().lower()
API_DOCS_SCOPE = os.getenv("PYTINCTURE_API_DOCS_SCOPE", "all").strip().lower()
if API_DOCS_SCOPE not in {"all", "public"}:
    raise RuntimeError("PYTINCTURE_API_DOCS_SCOPE must be all or public")
ENABLE_BFF_API_TOKENS = os.getenv("ENABLE_BFF_API_TOKENS", "false").lower() == "true"
BFF_API_CLIENT_REGISTRY = os.getenv("BFF_API_CLIENT_REGISTRY", "").strip()
if BFF_API_CLIENT_REGISTRY:
    from pathlib import Path as _RegistryPath
    BFF_API_CLIENT_REGISTRY = str(_RegistryPath(BFF_API_CLIENT_REGISTRY).expanduser().resolve())
    if not ENABLE_BFF_API_TOKENS:
        raise RuntimeError("BFF_API_CLIENT_REGISTRY requires ENABLE_BFF_API_TOKENS")
    if _RegistryPath(BFF_API_CLIENT_REGISTRY).is_relative_to(_RegistryPath(get_modules_path()).resolve()):
        raise RuntimeError("BFF_API_CLIENT_REGISTRY must be outside modules_path")
    api_clients.check_registry(BFF_API_CLIENT_REGISTRY)
REQUIRE_PUBLIC_BFF_TOKEN = os.getenv("REQUIRE_PUBLIC_BFF_TOKEN", "false").lower() == "true"
BFF_API_TOKEN_TTL_SECONDS = 900
if DIAGNOSTIC_DETAILS_MODE not in {"public", "minimal", "operator"}:
    raise RuntimeError(
        "PYTINCTURE_DIAGNOSTIC_DETAILS_MODE must be public, minimal, or operator"
    )
DIAGNOSTIC_OPERATOR_TOKEN = os.getenv(
    "PYTINCTURE_DIAGNOSTIC_OPERATOR_TOKEN", ""
)
app = FastAPI(
    title="pyTincture API",
    docs_url=None,
    redoc_url=None,
    openapi_url=None,
)
_BASE_APP_LIFESPAN = app.router.lifespan_context
logger = logging.getLogger("pytincture.security")
_configured_log_level = os.getenv("PYTINCTURE_LOG_LEVEL", "INFO").strip().upper()
logger.setLevel(getattr(logging, _configured_log_level, logging.INFO))
_DEFAULT_BROWSER_CONNECT_ORIGINS = (
    "https://pypi.org",
    "https://files.pythonhosted.org",
)
BROWSER_CONNECT_ORIGINS = tuple(_PYTINCTURE_CONFIG.browser_connect_origins)
SERVICE_PERMISSIONS_POLICY = ", ".join(
    f"{feature}=({'self' if getattr(_PYTINCTURE_CONFIG, f'allow_{feature}') else ''})"
    for feature in ("camera", "microphone", "geolocation", "payment")
)


def _service_content_security_policy() -> str:
    connect_sources = " ".join(
        (
            "'self'",
            *_DEFAULT_BROWSER_CONNECT_ORIGINS,
            *BROWSER_CONNECT_ORIGINS,
        )
    )
    script_sources = " ".join(_PYTINCTURE_CONFIG.browser_script_origins)
    style_sources = " ".join(_PYTINCTURE_CONFIG.browser_style_origins)
    font_sources = " ".join(_PYTINCTURE_CONFIG.browser_font_origins)
    frame_policy = ""
    if _PYTINCTURE_CONFIG.browser_frame_origins or _PYTINCTURE_CONFIG.browser_allow_blob_frames:
        frame_sources = ["'self'"]
        if _PYTINCTURE_CONFIG.browser_allow_blob_frames:
            frame_sources.append("blob:")
        frame_sources.extend(_PYTINCTURE_CONFIG.browser_frame_origins)
        frame_policy = f"frame-src {' '.join(frame_sources)}; "
    return (
        "default-src 'self'; object-src 'none'; base-uri 'self'; "
        f"{frame_policy}"
        "frame-ancestors 'none'; form-action 'self'; "
        f"script-src 'self' 'unsafe-inline' 'unsafe-eval' blob:{' ' + script_sources if script_sources else ''}; "
        f"style-src 'self' 'unsafe-inline'{' ' + style_sources if style_sources else ''}; "
        f"font-src 'self' data:{' ' + font_sources if font_sources else ''}; "
        f"img-src 'self' data: https:; connect-src {connect_sources}; "
        "worker-src 'self' blob:"
    )


SERVICE_CONTENT_SECURITY_POLICY = _service_content_security_policy()
TRUST_PROXY_HEADERS = os.getenv("PYTINCTURE_TRUST_PROXY_HEADERS", "false").lower() == "true"
CANONICAL_ORIGIN = os.getenv("PYTINCTURE_CANONICAL_ORIGIN", "").strip().rstrip("/")
ALLOWED_HOSTS = tuple(
    host.strip()
    for host in os.getenv("PYTINCTURE_ALLOWED_HOSTS", "").split(",")
    if host.strip()
)
DEVELOPMENT_WIDGET_VERSION_TEXT = os.getenv(
    "PYTINCTURE_DEV_WHEEL_VERSION", "99.99.99"
).strip()
try:
    DEVELOPMENT_WIDGET_VERSION = Version(DEVELOPMENT_WIDGET_VERSION_TEXT)
except InvalidVersion as exc:
    raise RuntimeError(
        "PYTINCTURE_DEV_WHEEL_VERSION must be a valid Python package version"
    ) from exc
try:
    WIDGET_TRUST_POLICY = canonical_widget_trust_policy(
        os.getenv("PYTINCTURE_WIDGET_TRUST_POLICY")
    )
except WidgetTrustPolicyError as exc:
    raise RuntimeError(f"invalid PYTINCTURE_WIDGET_TRUST_POLICY: {exc}") from exc
WIDGET_PUBLIC_INDEX_ALLOWLIST = frozenset(
    _PYTINCTURE_CONFIG.widget_public_index_allowlist
)
if CANONICAL_ORIGIN:
    _canonical_parts = urlsplit(CANONICAL_ORIGIN)
    if (
        _canonical_parts.scheme not in {"http", "https"}
        or not _canonical_parts.netloc
        or not _canonical_parts.hostname
        or _canonical_parts.username is not None
        or _canonical_parts.password is not None
        or _canonical_parts.path
        or _canonical_parts.query
        or _canonical_parts.fragment
    ):
        raise RuntimeError(
            "PYTINCTURE_CANONICAL_ORIGIN must be an HTTP(S) origin without a path"
        )
    try:
        _canonical_parts.port
    except ValueError as exc:
        raise RuntimeError("PYTINCTURE_CANONICAL_ORIGIN contains an invalid port") from exc
# One cache namespace is shared by every browser served by this process. A
# service restart creates a new value and invalidates the previous instance's
# frontend assets without changing application URLs.
FRONTEND_INSTANCE_UUID = uuid.uuid4().hex


class _OptionalOAuthError(Exception):
    """Placeholder used until the OAuth extra is loaded."""


class _OptionalOAuthTransportError(Exception):
    """Placeholder used until the OAuth HTTP transport is loaded."""


class _OptionalSamlValidationError(Exception):
    """Placeholder used until the SAML extra is loaded."""


class _DisabledMCP:
    """Compatibility surface when MCP is intentionally not installed/enabled."""

    async def list_tools(self):
        return []


OAuth = None
OAuthError = _OptionalOAuthError
OAuthTransportError = _OptionalOAuthTransportError
OAuthTimeout = None
FastMCP = None
OneLogin_Saml2_Auth = None
OneLogin_Saml2_Settings = None
OneLogin_Saml2_ValidationError = _OptionalSamlValidationError

# Optional dependencies are loaded by their enabled-feature paths below.
# Merely installing an extra must not add its imports to every cold start.


def _optional_dependency_error(feature: str, extra: str, exc: ImportError) -> RuntimeError:
    return RuntimeError(
        f"{feature} requires optional dependencies; install pytincture[{extra}]"
    )


def _build_dynamic_module_name(file_path: str, name_hint: str) -> str:
    """
    Build a stable module name for manually loaded source files.

    The name includes a sanitized hint for readability and a path hash to avoid
    collisions between different files that share a class name or basename.
    """
    return build_dynamic_module_name(file_path, name_hint, get_modules_path())


def _load_source_module(
    file_path: str,
    name_hint: str,
    *,
    expected_digest: str | None = None,
):
    """
    Load a Python source file using importlib-compatible sys.modules registration.
    """
    return load_source_module(
        file_path,
        name_hint,
        get_modules_path(),
        expected_digest=expected_digest,
    )

def reload_mcp_tools():
    global FastMCP, mcp, mcp_http_app
    
    # Step 1: Remove existing MCP-mounted routes to avoid duplicates
    # Filter out routes starting with "/mcp" to avoid duplicate mounts.
    app.router.routes = [
        route for route in app.router.routes
        if not route.path.startswith("/mcp")
    ]
    
    app.router.lifespan_context = _BASE_APP_LIFESPAN
    if os.getenv("ENABLE_MCP", "false").lower() != "true":
        mcp = _DisabledMCP()
        mcp_http_app = None
        return

    if FastMCP is None:
        try:
            from fastmcp import FastMCP as _FastMCP
        except ImportError as exc:
            raise _optional_dependency_error("MCP", "mcp", exc) from exc
        FastMCP = _FastMCP
    tool_specs = parse_tool_specs(os.getenv("MCP_TOOLS", "[]"))
    for tool_spec in tool_specs:
        validate_application_name(tool_spec.application)
    allowed_hosts = parse_string_list(
        "MCP_ALLOWED_HOSTS", os.getenv("MCP_ALLOWED_HOSTS", "[]")
    )
    allowed_origins = parse_string_list(
        "MCP_ALLOWED_ORIGINS", os.getenv("MCP_ALLOWED_ORIGINS", "[]")
    )
    auth = build_jwt_verifier(os.environ)
    operations = _BFF_REGISTRY_STATE.refresh(get_modules_path())
    _sync_bff_registry_snapshot()
    mcp = FastMCP(
        name="pytincture",
        auth=auth,
        mask_error_details=True,
        strict_input_validation=True,
    )
    register_bff_tools(mcp, tool_specs, operations, _invoke_mcp_bff)
    logger.info("MCP tools reloaded: %s", [spec.name for spec in tool_specs])

    mcp_http_app = build_streamable_app(
        mcp,
        path="/",
        allowed_hosts=allowed_hosts,
        allowed_origins=allowed_origins,
    )
    app.mount("/mcp", mcp_http_app)
    app.router.routes.insert(0, app.router.routes.pop())

    class _ExactMCPRoute:
        async def __call__(self, scope, receive, send):
            child_scope = dict(scope)
            child_scope["root_path"] = scope.get("root_path", "") + "/mcp"
            child_scope["path"] = "/"
            child_scope["raw_path"] = b"/"
            await mcp_http_app(child_scope, receive, send)

    app.router.routes.insert(0, Route("/mcp", endpoint=_ExactMCPRoute()))
    from fastmcp.utilities.lifespan import combine_lifespans

    app.router.lifespan_context = combine_lifespans(
        _BASE_APP_LIFESPAN, mcp_http_app.lifespan
    )

def _local_python_imports(file_path: str, modules_root: str) -> Set[str]:
    """Return local Python files directly imported by a browser module."""
    return local_python_imports(file_path, modules_root)


def _configured_browser_files(modules_root: str) -> Set[str]:
    return configured_browser_files(
        modules_root,
        os.getenv("PYTINCTURE_BROWSER_FILES", ""),
    )


def _browser_package_files(application: str) -> Set[str]:
    validate_application_name(application)
    return browser_package_files(
        application,
        get_modules_path(),
        os.getenv("PYTINCTURE_BROWSER_FILES", ""),
        max_files=APPCODE_MAX_FILES,
        _max_file_bytes=APPCODE_MAX_FILE_BYTES,
        _max_directories=BFF_APPLICATION_GRAPH_MAX_DIRECTORIES,
        _max_scanned_files=BFF_APPLICATION_GRAPH_MAX_SCANNED_FILES,
    )


def create_appcode_pkg_in_memory(host, protocol, application, replay_client=None):
    """Generate an explicit browser-safe app package in memory."""
    validate_application_name(application)
    return create_appcode_archive(
        host,
        protocol,
        application,
        get_modules_path(),
        get_parsed_output,
        replay_client,
        os.getenv("PYTINCTURE_BROWSER_FILES", ""),
        max_files=APPCODE_MAX_FILES,
        max_file_bytes=APPCODE_MAX_FILE_BYTES,
        max_total_bytes=APPCODE_MAX_TOTAL_BYTES,
        max_directories=BFF_APPLICATION_GRAPH_MAX_DIRECTORIES,
        max_scanned_files=BFF_APPLICATION_GRAPH_MAX_SCANNED_FILES,
        cache_validation_timeout_seconds=APPCODE_CACHE_VALIDATION_TIMEOUT_SECONDS,
        cache=APPCODE_ARCHIVE_CACHE,
    )


def _get_default_application() -> Optional[str]:
    configured = os.getenv("PYTINCTURE_DEFAULT_APPLICATION", "").strip()
    if not configured:
        return None
    try:
        validate_application_name(configured)
    except ValueError as exc:
        raise RuntimeError("PYTINCTURE_DEFAULT_APPLICATION is invalid") from exc
    return configured


@app.get("/", include_in_schema=False)
async def default_application_redirect():
    default_application = _get_default_application()
    if default_application is None:
        raise HTTPException(status_code=404, detail="No default application configured")
    application_path = quote(default_application, safe="")
    return RedirectResponse(url=f"/{application_path}", status_code=302)


def _diagnostic_details_visible(request: Request) -> bool:
    if DIAGNOSTIC_DETAILS_MODE == "public":
        return True
    if DIAGNOSTIC_DETAILS_MODE != "operator":
        return False
    scheme, separator, supplied = request.headers.get("authorization", "").partition(
        " "
    )
    return bool(
        separator
        and scheme.casefold() == "bearer"
        and DIAGNOSTIC_OPERATOR_TOKEN
        and hmac.compare_digest(supplied, DIAGNOSTIC_OPERATOR_TOKEN)
    )


def _diagnostic_response(
    payload: dict[str, Any],
    *,
    status_code: int = 200,
) -> JSONResponse:
    headers = {
        "Cache-Control": "private, no-store, max-age=0",
        "Pragma": "no-cache",
    }
    if DIAGNOSTIC_DETAILS_MODE == "operator":
        headers["Vary"] = "Authorization"
    return JSONResponse(payload, status_code=status_code, headers=headers)


@app.get("/healthz", include_in_schema=False)
async def health_check(request: Request):
    """Process liveness: successful while the ASGI worker can answer requests."""
    payload = {"status": "ok"}
    if _diagnostic_details_visible(request):
        payload["version"] = __version__
    return _diagnostic_response(payload)


@app.get("/_pytincture/edge-client", include_in_schema=False)
async def edge_client_probe(request: Request):
    """Expose only the bounded peer value needed to qualify proxy replacement."""
    client_host = str(request.client.host if request.client else "")[:255]
    return JSONResponse(
        {"client_host": client_host},
        headers={
            "Cache-Control": "private, no-store, max-age=0",
            "Pragma": "no-cache",
            "Vary": "Forwarded, X-Forwarded-For",
        },
    )


async def _run_bounded_thread_stage(
    gate: AsyncAdmissionGate,
    function: Callable,
    *args,
    timeout_seconds: float,
    unavailable_detail: str,
    **kwargs,
):
    """Offload blocking work without releasing capacity while a timed-out thread runs."""

    try:
        await gate.acquire()
    except AdmissionRejected as exc:
        raise HTTPException(
            status_code=503,
            detail=unavailable_detail,
            headers={"Retry-After": "1"},
        ) from exc

    task = asyncio.create_task(run_in_threadpool(function, *args, **kwargs))
    release_deferred = False

    def release_when_finished(completed: asyncio.Task) -> None:
        gate.release()
        try:
            completed.exception()
        except (asyncio.CancelledError, Exception):
            pass

    try:
        return await asyncio.wait_for(
            asyncio.shield(task), timeout=timeout_seconds
        )
    except asyncio.TimeoutError as exc:
        release_deferred = True
        task.add_done_callback(release_when_finished)
        raise HTTPException(
            status_code=503,
            detail=unavailable_detail,
            headers={"Retry-After": "1"},
        ) from exc
    except asyncio.CancelledError:
        release_deferred = True
        task.add_done_callback(release_when_finished)
        raise
    finally:
        if not release_deferred:
            gate.release()


_READINESS_CACHE_LOCK = asyncio.Lock()
_READINESS_CACHE_VALUE: Optional[
    tuple[float, tuple[Any, ...], bool, dict[str, bool]]
] = None


@app.get("/readyz", include_in_schema=False)
async def readiness_check(request: Request):
    """Traffic readiness for application files, frontend assets, and shared stores."""
    global _READINESS_CACHE_VALUE

    stores = {}
    if USE_REDIS_INSTANCE == "true":
        stores = {
            "session_store": USER_SESSION_DICT,
            "revocation_store": AUTH_SESSION_REVOCATIONS,
            "replay_store": BFF_REPLAY_TOKEN_STORE,
        }
    cache_key = (
        get_modules_path(),
        STATIC_PATH,
        tuple((name, id(store)) for name, store in stores.items()),
    )
    now = time.monotonic()
    cached = _READINESS_CACHE_VALUE
    if cached is not None and cached[0] > now and cached[1] == cache_key:
        ready, checks = cached[2], dict(cached[3])
    else:
        async with _READINESS_CACHE_LOCK:
            now = time.monotonic()
            cached = _READINESS_CACHE_VALUE
            if (
                cached is not None
                and cached[0] > now
                and cached[1] == cache_key
            ):
                ready, checks = cached[2], dict(cached[3])
            else:
                try:
                    ready, checks = await _run_bounded_thread_stage(
                        REMOTE_STORE_GATE,
                        readiness_report,
                        cache_key[0],
                        STATIC_PATH,
                        stores,
                        timeout_seconds=REMOTE_STORE_TIMEOUT_SECONDS,
                        unavailable_detail="Readiness dependency check timed out",
                    )
                except HTTPException:
                    ready = False
                    checks = {
                        "modules_path": False,
                        "frontend_index": False,
                        "frontend_runtime": False,
                        **{name: False for name in stores},
                    }
                _READINESS_CACHE_VALUE = (
                    time.monotonic() + READINESS_CACHE_TTL_SECONDS,
                    cache_key,
                    ready,
                    dict(checks),
                )
    payload: dict[str, Any] = {"status": "ready" if ready else "not-ready"}
    if _diagnostic_details_visible(request):
        payload["checks"] = checks
    return _diagnostic_response(
        payload,
        status_code=200 if ready else 503,
    )


@app.get("/favicon.ico", operation_id="getFavicon", responses={200: {"description": "Response (binary content for favicon.ico, or empty if not implemented)"}, 404: {"description": "JSONResponse (if file not found, but currently not handled)"}})
async def favicon():
    """
    Serves the favicon.ico file.
    """
    pass

@app.exception_handler(RequestValidationError)
async def validation_exception_handler(request, exc):
    return JSONResponse(
        status_code=422,
        content={"detail": sanitized_validation_errors(exc.errors())},
    )


@app.middleware("http")
async def application_name_middleware(request: Request, call_next):
    """Apply one application identifier policy to every matching route."""
    for route in request.app.router.routes:
        match, child_scope = route.matches(request.scope)
        if match is not Match.FULL:
            continue
        application = child_scope.get("path_params", {}).get("application")
        if application is not None:
            try:
                validate_application_name(application)
            except ValueError:
                return JSONResponse(
                    {"detail": "Application not found"}, status_code=404
                )
        break
    return await call_next(request)


@app.middleware("http")
async def development_auth_origin_middleware(request: Request, call_next):
    """Fail closed if the local-only dynamic-origin mode is exposed remotely."""
    if (
        ALLOW_DEVELOPMENT_AUTH_ORIGIN
        and not _is_loopback_network_request(request)
    ):
        return JSONResponse(
            {"detail": "Development authentication is loopback-only"},
            status_code=403,
        )
    return await call_next(request)


def _merge_vary_header(current: str, *values: str) -> str:
    merged: list[str] = []
    seen: set[str] = set()
    for value in (*current.split(","), *values):
        normalized = value.strip()
        key = normalized.casefold()
        if normalized and key not in seen:
            seen.add(key)
            merged.append(normalized)
    return ", ".join(merged)


def _private_response_required(request: Request) -> bool:
    path = request.url.path
    path_parts = path.split("/")
    if path.startswith("/frontend/") or (
        len(path_parts) > 2 and path_parts[2] == "frontend"
    ):
        # Exact framework assets are intentionally immutable and public. The
        # outer session middleware strips Set-Cookie and applies their public
        # cache policy after this middleware returns.
        return False
    docs_path = f"/{os.getenv('BFF_DOCS_PATH', 'bff-docs').lstrip('/')}"
    private_paths = {
        "/logs",
        "/_pytincture/state",
        "/docs",
        "/redoc",
        "/openapi.json",
        docs_path,
        f"{docs_path}/openapi.json",
    }
    if (
        path in private_paths
        or path.endswith(docs_path)
        or path.endswith(f"{docs_path}/openapi.json")
        or "/auth/" in path
        or path.endswith("/login")
        or "/classcall/" in path
        or path.endswith("/appcode/appcode.pyt")
        or path == "/mcp"
        or path.startswith("/mcp/")
    ):
        return True
    if request.headers.get("authorization"):
        return True
    session = request.scope.get("session")
    if not isinstance(session, dict):
        return False
    user = session.get("user")
    return isinstance(user, dict) and user.get("is_authenticated") is True


@app.middleware("http")
async def correlation_id_middleware(request: Request, call_next):
    started = time.monotonic()
    correlation_id = request_correlation_id(request.headers.get("x-request-id"))
    request.state.correlation_id = correlation_id
    response = await call_next(request)
    response.headers["X-Request-ID"] = correlation_id
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
    response.headers.setdefault(
        "Permissions-Policy", SERVICE_PERMISSIONS_POLICY
    )
    response.headers.setdefault(
        "Content-Security-Policy",
        SERVICE_CONTENT_SECURITY_POLICY,
    )
    if _private_response_required(request):
        # Route and authenticated-session classification is authoritative.
        # Application-provided cache directives cannot make protected data
        # public, including through malformed values containing that word.
        response.headers["Cache-Control"] = "private, no-store, max-age=0"
        response.headers["Pragma"] = "no-cache"
        response.headers["Vary"] = _merge_vary_header(
            response.headers.get("vary", ""),
            "Cookie",
            "Authorization",
        )
    csrf_token = request.session.get("csrf_token") if hasattr(request, "session") else None
    if csrf_token:
        response.set_cookie(
            _CSRF_COOKIE,
            csrf_token,
            max_age=AUTH_SESSION_MAX_AGE_SECONDS,
            path="/",
            secure=AUTH_SESSION_HTTPS_ONLY,
            httponly=False,
            samesite=AUTH_SESSION_SAME_SITE,
        )
    structured_log(
        logger,
        logging.INFO,
        "request.complete",
        client_id=(request.scope.get("pytincture.api_client") or {}).get("client_id"),
        correlation_id=correlation_id,
        method=request.method,
        path=request.url.path,
        status_code=response.status_code,
        duration_ms=round((time.monotonic() - started) * 1000, 3),
    )
    return response


@app.exception_handler(HTTPException)
async def sanitized_http_exception_handler(request: Request, exc: HTTPException):
    if isinstance(exc.detail, LimitDetail):
        diagnostic = exc.detail
        correlation_id = getattr(request.state, "correlation_id", request_correlation_id())
        structured_log(
            logger, logging.WARNING, "request.limit_exceeded",
            correlation_id=correlation_id, status_code=exc.status_code,
            setting=diagnostic.violation.setting, limit=diagnostic.violation.limit,
            observed=diagnostic.violation.observed, stage=diagnostic.violation.stage,
        )
        return JSONResponse(
            {**diagnostic.payload(), "correlation_id": correlation_id},
            status_code=exc.status_code,
            headers={**(exc.headers or {}), **diagnostic.headers()},
        )
    if exc.status_code >= 500:
        correlation_id = getattr(
            request.state,
            "correlation_id",
            request_correlation_id(),
        )
        structured_log(
            logger,
            logging.WARNING if exc.status_code in {503, 504} else logging.ERROR,
            "request.error",
            exc_info=exc.status_code not in {503, 504},
            correlation_id=correlation_id,
            status_code=exc.status_code,
            error_type=type(exc).__name__,
        )
        return JSONResponse(
            internal_error_payload(correlation_id),
            status_code=exc.status_code,
            headers={
                header: exc.headers[header]
                for header in ("Retry-After",)
                if exc.headers and header in exc.headers
            },
        )
    return JSONResponse({"detail": exc.detail}, status_code=exc.status_code, headers=exc.headers)


@app.exception_handler(Exception)
async def sanitized_exception_handler(request: Request, exc: Exception):
    correlation_id = getattr(
        request.state,
        "correlation_id",
        request_correlation_id(),
    )
    structured_log(
        logger,
        logging.ERROR,
        "request.error",
        exc_info=True,
        correlation_id=correlation_id,
        status_code=500,
        error_type=type(exc).__name__,
    )
    return JSONResponse(
        internal_error_payload(correlation_id),
        status_code=500,
    )

def get_widgetset(application, static_path):
    """
    Scan the application file and its imports to find the widgetset.
    """
    return discover_widgetset(application, static_path)


def _trusted_widget_manifest(widgetset: str) -> dict[str, Any] | None:
    if not widgetset:
        return None
    return trusted_widget_manifest(WIDGET_TRUST_POLICY, widgetset)


def _widget_public_index_allowed(widgetset: str) -> bool:
    distribution, separator, version_text = widgetset.partition("==")
    if not separator or not distribution.strip() or not version_text.strip():
        return False
    try:
        normalized = (
            f"{canonicalize_name(distribution.strip(), validate=True)}"
            f"=={Version(version_text.strip())}"
        )
    except (InvalidVersion, ValueError):
        return False
    return normalized in WIDGET_PUBLIC_INDEX_ALLOWLIST


def _available_backend_widget_sources(
    application: str,
    widgetset: str,
    modules_root: str,
) -> list[str]:
    """Return only deployment-owned widget wheels that currently exist."""

    distribution, separator, version_text = widgetset.partition("==")
    if not separator or not distribution.strip() or not version_text.strip():
        return []
    try:
        wheel_distribution = canonicalize_name(
            distribution.strip(), validate=True
        ).replace("-", "_")
        declared_version = Version(version_text.strip())
    except (InvalidVersion, ValueError):
        return []

    versions = [declared_version]
    if DEVELOPMENT_WIDGET_VERSION not in versions:
        versions.append(DEVELOPMENT_WIDGET_VERSION)
    sources: list[str] = []
    for version in versions:
        filename = f"{wheel_distribution}-{version}-py3-none-any.whl"
        if not _application_widget_wheel_allowed(
            application, filename, modules_root
        ):
            continue
        try:
            stat_contained_file(modules_root, filename)
        except (OSError, UnsafePath):
            continue
        sources.append(
            f"/{quote(application, safe='')}/appcode/{quote(filename, safe='+._-')}"
        )
    return sources


def _html_script_json(value: Any) -> str:
    """Serialize a value for a JSON expression inside an HTML script element."""

    return (
        json.dumps(value, ensure_ascii=True, separators=(",", ":"))
        .replace("<", "\\u003c")
        .replace(">", "\\u003e")
        .replace("&", "\\u0026")
    )

def create_pytincture_pkg_in_memory():
    """Generate a pytincture widgetset package in memory."""
    pytincture_folder = os.path.join(os.path.dirname(__file__), "../../pytincture")
    file_to_replace = "pytincture/__init__.py"

    in_memory_zip = io.BytesIO()
    with zipfile.ZipFile(in_memory_zip, 'w', zipfile.ZIP_DEFLATED) as zipf:
        for root, dirs, files in os.walk(pytincture_folder):
            dirs[:] = [
                directory
                for directory in dirs
                if not directory.startswith(".")
                and directory
                not in {"__pycache__", ".venv", "venv", "node_modules", "build", "dist"}
            ]
            for file in files:
                file_path = os.path.join(root, file)
                arcname = os.path.relpath(file_path, os.path.join(pytincture_folder, '..'))
                if arcname == file_to_replace:
                    zipf.writestr(arcname, '')
                else:
                    zipf.write(file_path, arcname)
    in_memory_zip.seek(0)
    return in_memory_zip

allowed_origins_env = os.environ.get("CORS_ALLOWED_ORIGINS", "")
allowed_origins = [origin.strip() for origin in allowed_origins_env.split(",") if origin.strip()]
allow_all_methods = ["*"]
allow_all_headers = ["*"]

if "*" in allowed_origins:
    raise RuntimeError(
        "CORS_ALLOWED_ORIGINS cannot use '*' with credentialed requests"
    )

if allowed_origins:
    app.add_middleware(
        CORSMiddleware,
        allow_origins=allowed_origins,
        allow_credentials=True,
        allow_methods=allow_all_methods,
        allow_headers=allow_all_headers,
        expose_headers=["X-Pytincture-SHA256", "X-Request-ID", "X-Pytincture-Limit", "X-Pytincture-Limit-Value", "X-Pytincture-Limit-Observed"],
    )
else:
    logger.info("CORS middleware disabled; set CORS_ALLOWED_ORIGINS to enable it")

if ALLOWED_HOSTS:
    app.add_middleware(
        TrustedHostMiddleware,
        allowed_hosts=ALLOWED_HOSTS,
        www_redirect=False,
    )

# Mount the frontend static files
STATIC_PATH = os.path.join(os.path.dirname(__file__), "../frontend/")
_PUBLIC_FRAMEWORK_FILES = frozenset({
    "pytincture.js",
    "dist/pytincture.js",
    "dist/pytincture.js.map",
    "dist/pytincture.esm.js",
    "dist/pytincture.esm.js.map",
    "dist/pytincture.min.js",
    "dist/pytincture.min.js.map",
    "bff-docs.js",
    "browser-runtimes.js",
    "microapps.js",
    "widget-assets.js",
    "vendor/swagger-ui/swagger-ui-bundle.js",
    "vendor/swagger-ui/swagger-ui.css",
    "vendor/materialdesignicons/materialdesignicons.css",
    "vendor/materialdesignicons/materialdesignicons.css.map",
    "vendor/materialdesignicons/fonts/materialdesignicons-webfont.woff2",
    f"integrity/pytincture-{__version__}.json",
    "pyodide/0.29.3/full/micropip-0.11.0-py3-none-any.whl",
    "pyodide/0.29.3/full/micropip-0.11.0-py3-none-any.whl.metadata",
    "pyodide/0.29.3/full/pyodide-lock.json",
    "pyodide/0.29.3/full/pyodide.asm.js",
    "pyodide/0.29.3/full/pyodide.asm.wasm",
    "pyodide/0.29.3/full/pyodide.js",
    "pyodide/0.29.3/full/python_stdlib.zip",
})


class _ManifestStaticFiles(StaticFiles):
    async def get_response(self, path: str, scope):
        normalized = path.replace("\\", "/").lstrip("/")
        if normalized not in _PUBLIC_FRAMEWORK_FILES:
            raise HTTPException(status_code=404, detail="Static asset not found")
        return await super().get_response(normalized, scope)


USE_REDIS_INSTANCE = os.environ.get("USE_REDIS_INSTANCE", "false").lower()
REMOTE_STORE_TIMEOUT_SECONDS = float(
    os.getenv("REMOTE_STORE_TIMEOUT_SECONDS", "2")
)
REMOTE_STORE_FAILURE_THRESHOLD = int(
    os.getenv("REMOTE_STORE_FAILURE_THRESHOLD", "3")
)
REMOTE_STORE_COOLDOWN_SECONDS = float(
    os.getenv("REMOTE_STORE_COOLDOWN_SECONDS", "15")
)
REMOTE_STORE_MAX_CONCURRENCY = int(
    os.getenv("REMOTE_STORE_MAX_CONCURRENCY", "8")
)
REMOTE_STORE_MAX_QUEUE = int(os.getenv("REMOTE_STORE_MAX_QUEUE", "16"))
REMOTE_STORE_QUEUE_TIMEOUT_SECONDS = float(
    os.getenv("REMOTE_STORE_QUEUE_TIMEOUT_SECONDS", "1")
)
READINESS_CACHE_TTL_SECONDS = float(
    os.getenv("READINESS_CACHE_TTL_SECONDS", "1")
)
if min(
    REMOTE_STORE_TIMEOUT_SECONDS,
    REMOTE_STORE_FAILURE_THRESHOLD,
    REMOTE_STORE_COOLDOWN_SECONDS,
    REMOTE_STORE_MAX_CONCURRENCY,
    REMOTE_STORE_QUEUE_TIMEOUT_SECONDS,
    READINESS_CACHE_TTL_SECONDS,
) <= 0 or REMOTE_STORE_MAX_QUEUE < 0:
    raise RuntimeError("optional remote-store limits must be valid and positive")
REMOTE_STORE_GATE = AsyncAdmissionGate(
    REMOTE_STORE_MAX_CONCURRENCY,
    REMOTE_STORE_MAX_QUEUE,
    REMOTE_STORE_QUEUE_TIMEOUT_SECONDS,
)
if  USE_REDIS_INSTANCE == "true":
    REDIS_UPSTASH_INSTANCE_URL = os.environ.get("REDIS_UPSTASH_INSTANCE_URL", "")
    REDIS_UPSTASH_INSTANCE_TOKEN =  os.environ.get("REDIS_UPSTASH_INSTANCE_TOKEN", "")
    _remote_store_options = {
        "timeout_seconds": REMOTE_STORE_TIMEOUT_SECONDS,
        "failure_threshold": REMOTE_STORE_FAILURE_THRESHOLD,
        "cooldown_seconds": REMOTE_STORE_COOLDOWN_SECONDS,
    }
    USER_SESSION_DICT = RedisDict(
        redis_url=REDIS_UPSTASH_INSTANCE_URL,
        redis_token=REDIS_UPSTASH_INSTANCE_TOKEN,
        key_prefix="session",
        **_remote_store_options,
    )
    AUTH_SESSION_REVOCATIONS = RedisDict(
        redis_url=REDIS_UPSTASH_INSTANCE_URL,
        redis_token=REDIS_UPSTASH_INSTANCE_TOKEN,
        key_prefix="revoked-session:",
        cache_reads=False,
        **_remote_store_options,
    )
    BFF_REPLAY_TOKEN_STORE: AtomicReplayStore = SharedReplayStoreAdapter(
        RedisDict(
            redis_url=REDIS_UPSTASH_INSTANCE_URL,
            redis_token=REDIS_UPSTASH_INSTANCE_TOKEN,
            key_prefix="bff-replay-token:",
            cache_reads=False,
            **_remote_store_options,
        )
    )
else:
    USER_SESSION_DICT = {}
    AUTH_SESSION_REVOCATIONS = {}
    BFF_REPLAY_TOKEN_STORE = LocalReplayStore(
        int(os.getenv("BFF_REPLAY_LOCAL_MAX_TOKENS", "10000")),
        int(os.getenv("BFF_REPLAY_LOCAL_MAX_TOKENS_PER_SESSION", "512")),
    )

MODULE_PATH = get_modules_path()


def build_bff_registry(modules_root: Optional[str] = None) -> Dict[tuple[str, str, str], Dict[str, Any]]:
    """Build the complete exported BFF registry without importing application code."""
    return _build_bff_registry(
        modules_root or get_modules_path(),
        manifest_loader=get_bff_manifest,
    )


BFF_REGISTRY_ROOT = os.path.realpath(MODULE_PATH)
BFF_CACHE_REVALIDATION = _PYTINCTURE_CONFIG.bff_cache_revalidation
# Reads the module globals below at call time, after they are configured.
BFF_LIMIT_POLICY = LimitPolicy(
    lambda setting: globals()[setting],
    parse_limit_ceilings(_PYTINCTURE_CONFIG.bff_limit_ceilings),
    lower_only=_PYTINCTURE_CONFIG.bff_limits_lower_only,
    hard_caps={"request_max_bytes": "MAX_REQUEST_BODY_BYTES"},
)
_BFF_REGISTRY_STATE = BFFRegistry(
    BFF_REGISTRY_ROOT,
    get_bff_manifest,
    autoload=False,
    revalidate=BFF_CACHE_REVALIDATION,
    prebuilt_manifest=_PYTINCTURE_CONFIG.bff_prebuilt_manifest,
    limit_violations=BFF_LIMIT_POLICY.violations,
)
BFF_REGISTRY = _BFF_REGISTRY_STATE.operations
BFF_REGISTRY_FAILURES: Dict[str, str] = {}


def _sync_bff_registry_snapshot() -> None:
    """Publish operation/failure snapshots and log only bounded safe metadata."""
    global BFF_REGISTRY_ROOT, BFF_REGISTRY, BFF_REGISTRY_FAILURES
    previous_failures = BFF_REGISTRY_FAILURES
    BFF_REGISTRY_ROOT = _BFF_REGISTRY_STATE.root
    BFF_REGISTRY = _BFF_REGISTRY_STATE.operations
    BFF_REGISTRY_FAILURES = dict(_BFF_REGISTRY_STATE.failures)
    if BFF_REGISTRY_FAILURES == previous_failures:
        return
    if BFF_REGISTRY_FAILURES:
        structured_log(
            logger,
            logging.WARNING,
            "bff.registry_files_rejected",
            rejected_count=len(BFF_REGISTRY_FAILURES),
            rejected_files=",".join(
                f"{path}:{BFF_REGISTRY_FAILURES[path]}"
                for path in sorted(BFF_REGISTRY_FAILURES)[:20]
            )[:2048],
        )
    else:
        structured_log(logger, logging.INFO, "bff.registry_files_recovered")


def reload_bff_registry(modules_root: Optional[str] = None):
    """Rebuild exported BFF operations, for example after development-time file changes."""
    _BFF_REGISTRY_STATE.reload(modules_root or get_modules_path())
    _sync_bff_registry_snapshot()
    return BFF_REGISTRY


def _registered_bff_operation(
    modules_root: str, relative_path: str, class_name: str, function_name: str
) -> Optional[Dict[str, Any]]:
    operation = _BFF_REGISTRY_STATE.operation(
        modules_root,
        relative_path,
        class_name,
        function_name,
    )
    _sync_bff_registry_snapshot()
    return operation

try:
    ALLOWED_NOAUTH_CLASSCALLS = json.loads(os.environ.get("ALLOWED_NOAUTH_CLASSCALLS", "[]"))
except json.JSONDecodeError as e:
    raise RuntimeError("Invalid JSON in ALLOWED_NOAUTH_CLASSCALLS environment variable") from e

try:
    APPLICATION_ADMISSION = parse_application_admission(
        os.environ.get("AUTH_APPLICATION_ADMISSION", "")
    )
except ValueError as exc:
    raise RuntimeError("Invalid AUTH_APPLICATION_ADMISSION configuration") from exc


def _service_worker_response(request: Request, *, allowed_scope: str) -> Response:
    """Serve bytes that change when the requested cache namespace changes."""

    marker_input = ":".join(
        (
            request.query_params.get("uuid", "")[:256],
            request.query_params.get("release", "")[:256],
        )
    )
    marker = hashlib.sha256(marker_input.encode("utf-8")).hexdigest()
    with open(os.path.join(STATIC_PATH, "sw.js"), encoding="utf-8") as worker_file:
        worker_source = worker_file.read()
    return Response(
        content=f"// pytincture-worker-namespace: {marker}\n{worker_source}",
        media_type="text/javascript",
        headers={
            "Cache-Control": "no-store, max-age=0",
            "Service-Worker-Allowed": allowed_scope,
        },
    )


@app.get("/frontend/sw.js", include_in_schema=False)
def service_worker_script(request: Request):
    """Serve the standalone worker with a framework-only maximum scope."""

    return _service_worker_response(request, allowed_scope="/")


@app.get("/{application}/frontend/sw.js", include_in_schema=False)
def application_service_worker_script(application: str, request: Request):
    """Serve an application-isolated worker under its frontend asset scope."""
    try:
        validate_application_name(application)
    except ValueError:
        raise HTTPException(status_code=404, detail="Application not found")
    return _service_worker_response(request, allowed_scope=f"/{application}/")


app.mount("/{application}/frontend", _ManifestStaticFiles(directory=STATIC_PATH), name="static")
app.mount("/frontend", _ManifestStaticFiles(directory=STATIC_PATH), name="static_frontend")

BFF_POLICY_HOOK: Optional[Callable[..., Any]] = None
USER_AUTHENTICATOR: Optional[Callable[..., Any]] = None


def set_bff_replay_token_store(store: AtomicReplayStore) -> AtomicReplayStore:
    """Install a vendor-neutral atomic store for optional BFF request proofs."""

    global BFF_REPLAY_TOKEN_STORE
    BFF_REPLAY_TOKEN_STORE = validate_atomic_replay_store(store)
    return BFF_REPLAY_TOKEN_STORE


def validate_bff_replay_store_configuration() -> None:
    """Fail closed when strict fleet-wide proof consumption is unsupported."""

    if not ENABLE_BFF_REPLAY_TOKENS:
        return
    store = validate_atomic_replay_store(BFF_REPLAY_TOKEN_STORE)
    if BFF_REPLAY_REQUIRE_SHARED_STORE and not store.shared_across_workers:
        raise RuntimeError(
            "BFF_REPLAY_REQUIRE_SHARED_STORE requires an atomic replay store "
            "shared by every worker; configure a custom provider or optional Redis"
        )


def set_bff_policy_hook(hook: Optional[Callable[..., Any]]):
    """
    Register (or clear) a global hook that runs before each backend_for_frontend call.
    The hook receives the resolved user session, policy metadata, and request context.
    """
    global BFF_POLICY_HOOK
    BFF_POLICY_HOOK = hook
    return hook


def _configured_bff_policy_hook() -> Optional[Callable[..., Any]]:
    if BFF_POLICY_HOOK is not None:
        return BFF_POLICY_HOOK
    dotted_path = os.getenv("BFF_POLICY_HOOK_PATH", "").strip()
    if not dotted_path:
        return None
    module_name, separator, attribute_name = dotted_path.rpartition(".")
    if not separator:
        raise RuntimeError("BFF_POLICY_HOOK_PATH must be a dotted callable path")
    hook = getattr(importlib.import_module(module_name), attribute_name)
    if not callable(hook):
        raise RuntimeError("BFF_POLICY_HOOK_PATH must resolve to a callable")
    return hook


def _refresh_bff_registry() -> Dict[tuple[str, str, str], Dict[str, Any]]:
    operations = _BFF_REGISTRY_STATE.refresh(get_modules_path())
    _sync_bff_registry_snapshot()
    return operations


def _validate_bff_policy_configuration(operations=None) -> None:
    if operations is None:
        operations = _refresh_bff_registry()
    if any(operation.get("policy") for operation in operations.values()):
        if _configured_bff_policy_hook() is None:
            raise RuntimeError(
                "@bff_policy exports require BFF_POLICY_HOOK_PATH or "
                "set_bff_policy_hook() before application startup"
            )


def validate_bff_policy_configuration() -> None:
    """Fail closed before serving when declared BFF policy cannot run."""
    _validate_bff_policy_configuration()


def _validate_bff_limit_configuration() -> None:
    """Refuse to serve declarations above the deployment's limit ceilings."""
    violations = _BFF_REGISTRY_STATE.limit_violations
    if violations:
        raise RuntimeError(
            "@bff_limits declarations exceed the deployment ceilings "
            "(see BFF_LIMIT_CEILINGS): " + "; ".join(sorted(violations))
        )


def validate_bff_registry_configuration() -> None:
    """Check policies and limits against one refreshed registry snapshot."""
    _validate_bff_policy_configuration(_refresh_bff_registry())
    _validate_bff_limit_configuration()


def validate_modules_path_trust_configuration() -> None:
    """Warn or fail when deployment-trusted application source is writable."""

    modules_path = get_modules_path()
    if not modules_path_appears_writable(modules_path):
        return
    if REQUIRE_READONLY_MODULES_PATH:
        raise RuntimeError(
            "MODULES_PATH is writable by the effective service account while "
            "PYTINCTURE_REQUIRE_READONLY_MODULES_PATH=true"
        )
    structured_log(
        logger,
        logging.WARNING,
        "security.modules_path_writable",
        modules_path=str(modules_path),
        enforcement=False,
        production_control=(
            "mount application source read-only and run as a non-root service user"
        ),
    )


def validate_microsoft_identity_admission_configuration() -> None:
    """Warn when production Microsoft admission relies on mutable email."""
    if not ENABLE_MICROSOFT_AUTH:
        return
    mutable_scopes: list[str] = []
    if os.getenv("ALLOWED_EMAILS", "").strip():
        mutable_scopes.append("global_allowed_emails")
    for application, rule in APPLICATION_ADMISSION.items():
        providers = rule.get("providers")
        applies_to_microsoft = providers is None or "microsoft" in providers
        uses_email = bool(rule.get("emails") or rule.get("email_domains"))
        has_stable_authorization = bool(
            rule.get("object_ids") or rule.get("subjects") or rule.get("roles")
        )
        if applies_to_microsoft and uses_email and not has_stable_authorization:
            mutable_scopes.append(application)
    if not mutable_scopes:
        return
    structured_log(
        logger,
        logging.WARNING,
        "security.microsoft_mutable_email_admission",
        scopes=",".join(sorted(mutable_scopes))[:1024],
        enforcement=False,
        production_control=(
            "authorize Microsoft users with tenant plus object_ids, or issuer "
            "plus subjects; treat email as display data"
        ),
    )


app.router.add_event_handler("startup", validate_modules_path_trust_configuration)
app.router.add_event_handler("startup", validate_bff_registry_configuration)
app.router.add_event_handler("startup", validate_bff_replay_store_configuration)
app.router.add_event_handler(
    "startup", validate_microsoft_identity_admission_configuration
)


def set_user_authenticator(authenticator: Optional[Callable[..., Any]]):
    """Register a local email/password authenticator that returns trusted user claims."""
    global USER_AUTHENTICATOR
    USER_AUTHENTICATOR = authenticator
    return authenticator


def revoke_session(session_id: str) -> None:
    """Revoke through an optional shared store; base deployments stay stateless."""
    if session_id:
        if USE_REDIS_INSTANCE != "true":
            return
        expires_at = time.time() + AUTH_SESSION_MAX_AGE_SECONDS
        set_with_ttl = getattr(AUTH_SESSION_REVOCATIONS, "set_with_ttl", None)
        if callable(set_with_ttl):
            set_with_ttl(session_id, expires_at, AUTH_SESSION_MAX_AGE_SECONDS)
        else:
            for revoked_id, revoked_until in tuple(AUTH_SESSION_REVOCATIONS.items()):
                try:
                    if float(revoked_until) <= time.time():
                        del AUTH_SESSION_REVOCATIONS[revoked_id]
                except (TypeError, ValueError):
                    continue
            AUTH_SESSION_REVOCATIONS[session_id] = expires_at


def _session_is_revoked(session_id: str) -> bool:
    try:
        expires_at = AUTH_SESSION_REVOCATIONS.get(session_id)
    except Exception:  # noqa: BLE001 - configured revocation store must fail closed
        if USE_REDIS_INSTANCE == "true":
            logger.exception("Shared session revocation lookup failed; rejecting session")
            return True
        raise
    if expires_at is None:
        return False
    try:
        if float(expires_at) > time.time():
            return True
    except (TypeError, ValueError):
        return True
    try:
        del AUTH_SESSION_REVOCATIONS[session_id]
    except (KeyError, TypeError):
        pass
    return False


def _configured_user_authenticator() -> Optional[Callable[..., Any]]:
    if USER_AUTHENTICATOR is not None:
        return USER_AUTHENTICATOR
    dotted_path = os.getenv("AUTH_USER_AUTHENTICATOR", "").strip()
    if not dotted_path:
        return None
    module_name, separator, attribute_name = dotted_path.rpartition(".")
    if not separator:
        raise RuntimeError("AUTH_USER_AUTHENTICATOR must be a dotted callable path")
    authenticator = getattr(importlib.import_module(module_name), attribute_name)
    if not callable(authenticator):
        raise RuntimeError("AUTH_USER_AUTHENTICATOR must resolve to a callable")
    return authenticator


def _allowed_email(email: str) -> bool:
    return allowed_email(email, os.getenv("ALLOWED_EMAILS", ""))


def _is_literal_loopback_host(value: str) -> bool:
    try:
        parsed = urlsplit(f"//{value.strip()}")
        if (
            not parsed.hostname
            or parsed.username is not None
            or parsed.password is not None
            or parsed.path
            or parsed.query
            or parsed.fragment
            or not ipaddress.ip_address(parsed.hostname).is_loopback
        ):
            return False
        parsed.port
        return True
    except ValueError:
        return False


def _is_literal_loopback_origin(value: str) -> bool:
    try:
        parsed = urlsplit(value)
        if (
            parsed.scheme not in {"http", "https"}
            or not parsed.hostname
            or parsed.username is not None
            or parsed.password is not None
            or not ipaddress.ip_address(parsed.hostname).is_loopback
        ):
            return False
        parsed.port
        return True
    except ValueError:
        return False


def _is_loopback_network_request(request: Request) -> bool:
    if request.client is None:
        return False
    try:
        return ipaddress.ip_address(request.client.host).is_loopback
    except ValueError:
        return False


def _is_loopback_development_request(request: Request) -> bool:
    """Return whether passwordless development login is wholly loopback.

    A reverse proxy connected over loopback can otherwise launder a remote
    request into the password bypass. Forwarded headers are deliberately
    ignored; the direct Host and any browser Origin/Referer must independently
    identify a literal loopback IP address.
    """

    if not _is_loopback_network_request(request):
        return False
    if not _is_literal_loopback_host(request.headers.get("host", "")):
        return False

    for header_name in ("origin", "referer"):
        header_value = request.headers.get(header_name)
        if header_value and not _is_literal_loopback_origin(header_value):
            return False
    return True


def _verify_configured_password(email: str, password: str) -> bool:
    return verify_password(email, password, os.getenv("AUTH_PASSWORD_HASHES", ""))


_SENSITIVE_USER_CLAIM_KEYS = SENSITIVE_USER_CLAIM_KEYS


def _configured_local_user_claims(email: str) -> Dict[str, Any]:
    """Load profile claims separately from password verification.

    AUTH_USER_CLAIMS is the preferred source. DEFAULT_APP_USERS remains a
    compatibility fallback, but any password or token fields are discarded.
    """
    raw_claims = os.getenv("AUTH_USER_CLAIMS", "").strip()
    source_name = "AUTH_USER_CLAIMS"
    if not raw_claims:
        raw_claims = os.getenv("DEFAULT_APP_USERS", "").strip()
        source_name = "DEFAULT_APP_USERS"
    return local_user_claims(email, raw_claims, source_name)


async def _authenticate_local_user(
    request: Request, email: str, password: str
) -> Dict[str, Any]:
    if not ENABLE_USER_LOGIN:
        raise HTTPException(status_code=403, detail="User login not enabled")
    normalized_email = str(email or "").strip().casefold()
    if len(normalized_email) > AUTH_LOGIN_EMAIL_MAX_CHARS or len(password or "") > AUTH_LOGIN_PASSWORD_MAX_CHARS:
        raise HTTPException(status_code=400, detail="Login fields exceed configured limits")
    peer = request.client.host if request.client is not None else "unknown"
    account_key = hashlib.sha256(normalized_email.encode("utf-8")).hexdigest()
    retry_after = 0
    for key in (f"peer:{peer}", f"account:{account_key}"):
        allowed, retry_after = AUTH_LOGIN_RATE_LIMITER.allow(key)
        if not allowed:
            raise HTTPException(
                status_code=429,
                detail="Too many login attempts",
                headers={"Retry-After": str(retry_after)},
            )

    email_allowed = bool(normalized_email and _allowed_email(normalized_email))
    if not normalized_email or not isinstance(password, str):
        password = ""

    try:
        await PASSWORD_HASH_GATE.acquire()
    except AdmissionRejected as exc:
        raise HTTPException(
            status_code=503,
            detail="Password verification capacity is temporarily exhausted",
            headers={"Retry-After": "1"},
        ) from exc

    release_gate = True
    verifier_task = None
    try:
        authenticator = _configured_user_authenticator()
        verifier = authenticator or _verify_configured_password
        verifier_args = () if authenticator is not None else (normalized_email, password)
        verifier_kwargs = (
            {"email": normalized_email, "password": password, "request": request}
            if authenticator is not None
            else {}
        )
        if authenticator is not None and inspect.iscoroutinefunction(authenticator):
            authenticated = await asyncio.wait_for(
                authenticator(
                    email=normalized_email, password=password, request=request
                ),
                timeout=AUTH_PASSWORD_HASH_TIMEOUT_SECONDS,
            )
        else:
            verifier_task = asyncio.create_task(
                run_in_threadpool(verifier, *verifier_args, **verifier_kwargs)
            )
            try:
                authenticated = await asyncio.wait_for(
                    asyncio.shield(verifier_task),
                    timeout=AUTH_PASSWORD_HASH_TIMEOUT_SECONDS,
                )
            except (asyncio.TimeoutError, asyncio.CancelledError):
                if not verifier_task.done():
                    verifier_task.add_done_callback(
                        lambda _task: PASSWORD_HASH_GATE.release()
                    )
                    release_gate = False
                raise
        if authenticator is not None:
            if inspect.isawaitable(authenticated):
                authenticated = await asyncio.wait_for(
                    authenticated, timeout=AUTH_PASSWORD_HASH_TIMEOUT_SECONDS
                )
            if not authenticated or not email_allowed:
                raise HTTPException(status_code=401, detail="Invalid email or password")
            if authenticated is True:
                return {"email": normalized_email}
            if not isinstance(authenticated, dict):
                raise RuntimeError("User authenticator must return a mapping, True, or False")
            return {**authenticated, "email": normalized_email}
        password_valid = bool(authenticated)
    except asyncio.TimeoutError as exc:
        raise HTTPException(
            status_code=503,
            detail="Password verification timed out",
            headers={"Retry-After": "1"},
        ) from exc
    finally:
        if release_gate:
            PASSWORD_HASH_GATE.release()

    if password_valid and email_allowed:
        return _configured_local_user_claims(normalized_email)

    if (
        ENABLE_DEV_EMAIL_LOGIN
        and email_allowed
        and os.getenv("ALLOWED_EMAILS", "").strip()
        and _is_loopback_development_request(request)
    ):
        logger.warning("Using loopback-only development email login for %s", normalized_email)
        return _configured_local_user_claims(normalized_email)

    raise HTTPException(status_code=401, detail="Invalid email or password")


def _normalize_file_identifier(value: str) -> str:
    try:
        return normalize_relative_path(value)
    except UnsafePath:
        return ""


def _canonical_bff_identifier(value: str) -> str:
    normalized = _normalize_file_identifier(value)
    if not normalized:
        return ""
    if not normalized.endswith(".py"):
        normalized += ".py"
    return normalized


def is_noauth_allowed(
    file_name: str,
    class_name: str,
    function_name: str,
    application: Optional[str] = None,
) -> bool:
    """
    Check if the given file, class, and function is allowed to be called without auth.
    Module matching is exact after adding an omitted `.py` suffix. Auth-enabled
    applications must also name the application so one grant cannot authorize a
    same-named operation in another application.
    """
    requested_file = _canonical_bff_identifier(file_name)
    if not requested_file:
        return False

    for entry in ALLOWED_NOAUTH_CLASSCALLS:
        entry_file = _canonical_bff_identifier(str(entry.get("file", "")))
        if entry_file != requested_file:
            continue
        entry_application = str(entry.get("application") or "").strip()
        if entry_application != str(application or ""):
            continue
        if (
            entry.get("class") == class_name
            and entry.get("function") == function_name
        ):
            return True
    return False


def _public_bff_operation(application: str, module: str, class_name: str, method: str) -> bool:
    return not (
        ENABLE_GOOGLE_AUTH or ENABLE_MICROSOFT_AUTH or ENABLE_USER_LOGIN or ENABLE_SAML_AUTH
    ) or is_noauth_allowed(module, class_name, method, application)


def _bff_api_token_serializer():
    # Separate purpose from browser cookies, OAuth state and request proofs.
    return URLSafeTimedSerializer(
        SAML_SECRET_KEY, salt="pytincture-bff-api-v1",
        signer_kwargs={"digest_method": hashlib.sha256},
    )


def _validate_api_client_transport(request: Request):
    if (ALLOW_DEVELOPMENT_AUTH_ORIGIN or ENABLE_DEV_EMAIL_LOGIN) and _is_loopback_network_request(request):
        return
    scheme = request.url.scheme
    if TRUST_PROXY_HEADERS:
        scheme = request.headers.get("x-forwarded-proto", scheme).split(",", 1)[0].strip()
    if scheme != "https":
        raise HTTPException(status_code=403, detail="API client credentials require HTTPS")


async def _api_client_store(function, *args):
    try:
        return await _run_bounded_thread_stage(
            REMOTE_STORE_GATE, function, BFF_API_CLIENT_REGISTRY, *args,
            timeout_seconds=REMOTE_STORE_TIMEOUT_SECONDS,
            unavailable_detail="API client registry is temporarily unavailable",
        )
    except (OSError, ValueError, sqlite3.Error):
        raise HTTPException(status_code=503, detail="API client registry is temporarily unavailable") from None


async def _authenticate_bff_api_token(request: Request, application: str):
    authorization = request.headers.get("authorization", "")
    scheme, _, token = authorization.partition(" ")
    if not ENABLE_BFF_API_TOKENS or scheme.lower() != "bearer" or not token or len(token) > 16384:
        raise HTTPException(status_code=401, detail="Invalid BFF access token")
    try:
        payload = _bff_api_token_serializer().loads(token, max_age=BFF_API_TOKEN_TTL_SECONDS)
    except BadSignature:
        raise HTTPException(status_code=401, detail="Invalid or expired BFF access token") from None
    if not isinstance(payload, dict) or payload.get("version") != 1:
        raise HTTPException(status_code=401, detail="Invalid BFF access token")
    if payload.get("application") != application:
        raise HTTPException(status_code=403, detail="Token is not authorized for this application")
    if payload.get("kind") == "api_client":
        if not BFF_API_CLIENT_REGISTRY:
            raise HTTPException(status_code=401, detail="API client authentication is disabled")
        _validate_api_client_transport(request)
        client = await _api_client_store(api_clients.get_client, payload.get("client_id"))
        if (not client or not client["enabled"] or client["application"] != application
                or not isinstance(payload.get("revision"), str)
                or not hmac.compare_digest(client["revision"], payload["revision"])):
            raise HTTPException(status_code=401, detail="API client token expired or revoked")
        request.scope["pytincture.bff_api_token"] = True
        request.scope["pytincture.api_client"] = client
        return {
            "client_id": client["client_id"], "application": application,
            "subject": client["client_id"],
            "email": "", "name": client["client_id"],
            "auth_type": "api_client", "auth_provider": "api_client",
            "is_authenticated": True, "roles": [],
        }
    scope = payload.get("scope")
    if scope not in {"external", "public", "session"}:
        raise HTTPException(status_code=403, detail="Token is not authorized for this method")
    session = payload.get("session")
    if not isinstance(session, dict):
        raise HTTPException(status_code=401, detail="Invalid BFF access token")
    # Validate the original session's age, identity, admission and optional shared
    # revocation without installing a browser cookie on the API caller.
    token_request = Request({**request.scope, "session": session})
    user = await require_auth(token_request)
    if not isinstance(user, dict) or user.get("is_authenticated") is not True:
        raise HTTPException(status_code=401, detail="Token session expired or revoked")
    _assert_application_audience(user, application)
    request.scope["pytincture.bff_api_token"] = True
    request.scope["pytincture.bff_api_token_scope"] = scope
    return user


def _assert_application_audience(user: Any, application: Optional[str]) -> None:
    if not application or not isinstance(user, dict):
        return
    if user.get("is_authenticated") is not True:
        return
    audience = str(user.get("application") or "")
    if not audience or not hmac.compare_digest(audience, application):
        raise HTTPException(status_code=403, detail="Session is not authorized for this application")
    if not identity_is_admitted(APPLICATION_ADMISSION, application, user):
        raise HTTPException(status_code=403, detail="Identity is not authorized for this application")


@dataclass(frozen=True, slots=True)
class _ApplicationGraphSnapshot:
    identifiers: frozenset[str]
    source_fingerprints: tuple[tuple[Any, ...], ...]
    directory_fingerprints: tuple[tuple[Any, ...], ...]


class _ApplicationGraphCache:
    """Bounded per-worker cache for application BFF membership graphs."""

    def __init__(self, max_entries: int, *, revalidate: bool = True):
        if max_entries <= 0:
            raise ValueError("application graph cache size must be positive")
        self.max_entries = max_entries
        self.revalidate = revalidate
        self._entries: OrderedDict[
            tuple[Any, ...], _ApplicationGraphSnapshot
        ] = OrderedDict()
        self._build_locks: dict[tuple[Any, ...], threading.Lock] = {}
        self._lock = threading.Lock()

    @staticmethod
    def _is_current(
        modules_root: str,
        snapshot: _ApplicationGraphSnapshot,
    ) -> bool:
        for relative_path, *identity in snapshot.source_fingerprints:
            try:
                current = stat_contained_file(modules_root, relative_path)
            except (OSError, UnsafePath):
                return False
            if current.identity != tuple(identity):
                return False
        for path, *identity in snapshot.directory_fingerprints:
            try:
                current = os.stat(path, follow_symlinks=False)
            except OSError:
                return False
            if (
                current.st_dev,
                current.st_ino,
                current.st_mtime_ns,
                current.st_ctime_ns,
            ) != tuple(identity):
                return False
        return True

    def get_or_create(
        self,
        key: tuple[Any, ...],
        modules_root: str,
        factory: Callable[[], _ApplicationGraphSnapshot],
    ) -> _ApplicationGraphSnapshot:
        snapshot = self._get_current(key, modules_root)
        if snapshot is not None:
            return snapshot
        with self._lock:
            build_lock = self._build_locks.setdefault(key, threading.Lock())

        # Serialize cold discovery per application without making one slow
        # application's scan block warm hits or builds for another application.
        with build_lock:
            snapshot = self._get_current(key, modules_root)
            if snapshot is not None:
                return snapshot
            # Retry once if a development edit races discovery, then fail
            # closed rather than caching a graph assembled from mixed revisions.
            for _attempt in range(2):
                snapshot = factory()
                if self._is_current(modules_root, snapshot):
                    break
            else:
                raise HTTPException(
                    status_code=503,
                    detail="Application files changed during graph discovery",
                )
            with self._lock:
                self._entries[key] = snapshot
                self._entries.move_to_end(key)
                while len(self._entries) > self.max_entries:
                    evicted_key, _evicted = self._entries.popitem(last=False)
                    self._build_locks.pop(evicted_key, None)
            return snapshot

    def _get_current(
        self,
        key: tuple[Any, ...],
        modules_root: str,
    ) -> _ApplicationGraphSnapshot | None:
        with self._lock:
            snapshot = self._entries.get(key)
        if snapshot is None:
            return None
        # Cold discovery is always validated. Only warm freshness checks can
        # be disabled for deployments whose application files do not change.
        current = not self.revalidate or self._is_current(modules_root, snapshot)
        with self._lock:
            if self._entries.get(key) is not snapshot:
                return None
            if not current:
                self._entries.pop(key, None)
                return None
            self._entries[key] = snapshot
            self._entries.move_to_end(key)
            return snapshot


def _build_application_graph_snapshot(
    application: str,
    modules_root: str,
    raw_patterns: str,
) -> _ApplicationGraphSnapshot:
    secure_files: dict[str, Any] = {}
    scanned_directories: set[str] = set()
    files = browser_package_files(
        application,
        modules_root,
        raw_patterns,
        max_files=APPCODE_MAX_FILES,
        _secure_files=secure_files,
        _max_file_bytes=APPCODE_MAX_FILE_BYTES,
        _max_directories=BFF_APPLICATION_GRAPH_MAX_DIRECTORIES,
        _max_scanned_files=BFF_APPLICATION_GRAPH_MAX_SCANNED_FILES,
        _scanned_directories=scanned_directories,
    )
    source_fingerprints: list[tuple[Any, ...]] = []
    identifiers: set[str] = set()
    aggregate_bytes = 0
    relevant_directories = {modules_root, *scanned_directories}
    for file_path in sorted(path for path in files if path.endswith(".py")):
        relative_path = os.path.relpath(file_path, modules_root).replace(os.sep, "/")
        try:
            secure_file = secure_files.get(file_path) or read_contained_file(
                modules_root,
                relative_path,
                max_bytes=APPCODE_MAX_FILE_BYTES,
            )
        except (OSError, UnsafePath) as exc:
            detail = (
                "Application graph file-size limit exceeded"
                if isinstance(exc, UnsafePath) and "size limit" in str(exc)
                else "Application graph source is unavailable"
            )
            status_code = 413 if "size limit" in detail else 404
            raise HTTPException(status_code=status_code, detail=detail) from exc
        aggregate_bytes += secure_file.size
        if aggregate_bytes > APPCODE_MAX_TOTAL_BYTES:
            raise HTTPException(
                status_code=413,
                detail="Application graph aggregate-size limit exceeded",
            )
        identifiers.add(secure_file.relative_path)
        source_fingerprints.append(
            (secure_file.relative_path, *secure_file.identity)
        )
        parent = os.path.dirname(secure_file.path)
        while os.path.commonpath((modules_root, parent)) == modules_root:
            relevant_directories.add(parent)
            if parent == modules_root:
                break
            parent = os.path.dirname(parent)

    if len(relevant_directories) > BFF_APPLICATION_GRAPH_MAX_DIRECTORIES:
        raise HTTPException(
            status_code=413,
            detail="Application graph directory limit exceeded",
        )
    directory_fingerprints = []
    for path in sorted(relevant_directories):
        metadata = os.stat(path, follow_symlinks=False)
        directory_fingerprints.append(
            (
                path,
                metadata.st_dev,
                metadata.st_ino,
                metadata.st_mtime_ns,
                metadata.st_ctime_ns,
            )
        )
    return _ApplicationGraphSnapshot(
        identifiers=frozenset(identifiers),
        source_fingerprints=tuple(source_fingerprints),
        directory_fingerprints=tuple(directory_fingerprints),
    )


def _application_bff_identifiers(application: str, modules_root: str) -> Set[str]:
    """Return cached exact modules delivered to one browser application."""
    validate_application_name(application)
    root = os.path.realpath(modules_root)
    raw_patterns = os.getenv("PYTINCTURE_BROWSER_FILES", "")
    key = (
        root,
        application,
        raw_patterns,
        APPCODE_MAX_FILES,
        APPCODE_MAX_FILE_BYTES,
        APPCODE_MAX_TOTAL_BYTES,
        BFF_APPLICATION_GRAPH_MAX_DIRECTORIES,
        BFF_APPLICATION_GRAPH_MAX_SCANNED_FILES,
    )
    try:
        snapshot = APPLICATION_GRAPH_CACHE.get_or_create(
            key,
            root,
            lambda: _build_application_graph_snapshot(
                application,
                root,
                raw_patterns,
            ),
        )
    except HTTPException as exc:
        if exc.status_code == 404:
            raise HTTPException(status_code=404, detail="Application not found") from None
        raise
    return set(snapshot.identifiers)


def _enforce_declared_bff_policy(
    user: Any,
    policy: Dict[str, Any],
    *,
    application: Optional[str],
    function_name: str,
) -> None:
    """Enforce standard policy claims before invoking an application hook."""
    if not policy:
        return
    claims = _coerce_policy_user(user)
    comparisons = {
        "issuer": claims.get("issuer", claims.get("iss")),
        "tenant": claims.get("tenant", claims.get("tenant_id", claims.get("tid"))),
        "provider": claims.get("auth_provider"),
        "auth_provider": claims.get("auth_provider"),
        "application": application,
        "operation": function_name,
    }
    for key, actual in comparisons.items():
        expected = policy.get(key)
        if expected is not None and str(actual or "") != str(expected):
            raise HTTPException(status_code=403, detail="BFF policy denied")
    required_role = policy.get("role")
    required_roles = policy.get("roles")
    if required_role is not None:
        required_roles = [required_role]
    if required_roles is not None:
        if isinstance(required_roles, str):
            required_roles = [required_roles]
        actual_roles = set(_normalize_auth_roles(claims.get("roles", claims.get("role"))))
        expected_roles = set(_normalize_auth_roles(required_roles))
        if not expected_roles or not expected_roles.issubset(actual_roles):
            raise HTTPException(status_code=403, detail="BFF policy denied")


def _coerce_policy_user(user: Any) -> Dict[str, Any]:
    if isinstance(user, dict):
        return user
    if user == "noauth":
        return {
            "email": "",
            "password": "",
            "picture": "appcode/profile.png",
            "auth_type": "noauth",
            "is_authenticated": False,
        }
    return {"value": user}


def _clear_auth_session(request: Request) -> None:
    for key in (
        "user",
        "session_id",
        "csrf_token",
        "saml_name_id",
        "saml_session_index",
        "saml_provider_id",
        "saml_request_id",
        "auth_issued_at",
        "auth_expires_at",
        "login_csrf_token",
    ):
        request.session.pop(key, None)


def _normalize_auth_roles(value: Any) -> List[str]:
    return normalize_roles(value)


_DEFAULT_AUTH_SESSION_CLAIM_KEYS = {
    "id",
    "role",
    "plan",
    "next_billing",
    "theme",
    "sidebar",
    "issuer",
    "subject",
    "tenant",
}


def _auth_session_claim_keys() -> Set[str]:
    configured = {
        key.strip()
        for key in os.getenv("AUTH_SESSION_CLAIM_KEYS", "").split(",")
        if key.strip() and key.strip().casefold() not in _SENSITIVE_USER_CLAIM_KEYS
    }
    return _DEFAULT_AUTH_SESSION_CLAIM_KEYS | configured


def _safe_session_claim_value(value: Any) -> bool:
    try:
        encoded = json.dumps(value, separators=(",", ":"))
    except (TypeError, ValueError):
        return False
    return len(encoded.encode("utf-8")) <= 1024


def _canonical_json_bytes(value: Any) -> bytes:
    return json.dumps(
        value,
        allow_nan=False,
        ensure_ascii=False,
        separators=(",", ":"),
        sort_keys=True,
    ).encode("utf-8")


def _reject_oversized_session_identity(session_user: Mapping[str, Any]) -> None:
    if len(session_user) > AUTH_SESSION_MAX_CLAIM_COUNT:
        raise HTTPException(
            status_code=401,
            detail="Authenticated identity exceeds session limits",
        )
    try:
        identity_bytes = _canonical_json_bytes(session_user)
    except (TypeError, ValueError) as exc:
        raise HTTPException(
            status_code=401,
            detail="Authenticated identity exceeds session limits",
        ) from exc
    if len(identity_bytes) > AUTH_SESSION_MAX_IDENTITY_BYTES:
        raise HTTPException(
            status_code=401,
            detail="Authenticated identity exceeds session limits",
        )


def _signed_session_cookie_size(session: Mapping[str, Any]) -> int:
    encoded = base64.b64encode(_canonical_json_bytes(session))
    return len(TimestampSigner(SAML_SECRET_KEY).sign(encoded))


def _build_auth_session_user(
    user_info: Any,
    *,
    auth_type: Optional[str] = None,
    auth_provider: Optional[str] = None,
    auth_provider_label: Optional[str] = None,
) -> Dict[str, Any]:
    """Build the compact, stable identity stored in the signed session cookie."""
    try:
        source = dict(user_info or {})
    except (TypeError, ValueError) as exc:
        raise HTTPException(status_code=400, detail="Invalid authenticated user data") from exc

    email = str(source.get("email") or "").strip()
    if not email:
        raise HTTPException(status_code=400, detail="Authenticated user is missing an email address")

    resolved_auth_type = str(auth_type or source.get("auth_type") or "").strip()
    resolved_provider = str(auth_provider or source.get("auth_provider") or "").strip()
    resolved_provider_label = str(
        auth_provider_label or source.get("auth_provider_label") or ""
    ).strip()

    session_user: Dict[str, Any] = {
        "session_version": AUTH_SESSION_SCHEMA_VERSION,
        "email": email,
        "name": str(source.get("name") or "").strip(),
        "picture": str(source.get("picture") or "appcode/profile.png"),
        "auth_type": resolved_auth_type,
        "roles": _normalize_auth_roles(source.get("roles", source.get("role"))),
        "is_authenticated": True,
    }
    reserved_claims = set(session_user) | {
        "password",
        "password_hash",
        "secret",
        "token",
        "access_token",
        "refresh_token",
        "id_token",
        "saml",
    }
    for claim_name in sorted(_auth_session_claim_keys()):
        if (
            claim_name not in reserved_claims
            and claim_name.casefold() not in _SENSITIVE_USER_CLAIM_KEYS
            and claim_name in source
            and _safe_session_claim_value(source[claim_name])
        ):
            session_user[claim_name] = source[claim_name]
    if resolved_provider:
        session_user["auth_provider"] = resolved_provider
    if resolved_provider_label:
        session_user["auth_provider_label"] = resolved_provider_label
    issuer = str(source.get("issuer") or source.get("iss") or "").strip()
    subject = str(source.get("subject") or source.get("sub") or "").strip()
    tenant = str(source.get("tenant") or source.get("tid") or "").strip()
    object_id = str(source.get("object_id") or source.get("oid") or "").strip()
    if issuer:
        session_user["issuer"] = issuer
    if subject:
        session_user["subject"] = subject
    if tenant:
        session_user["tenant"] = tenant
    if object_id:
        session_user["oid"] = object_id

    saml_source = source.get("saml")
    if isinstance(saml_source, dict):
        saml_identity = {
            "provider_id": str(saml_source.get("provider_id") or resolved_provider),
            "provider_label": str(
                saml_source.get("provider_label") or resolved_provider_label
            ),
            "name_id": str(saml_source.get("name_id") or ""),
        }
        session_user["saml"] = {
            key: value for key, value in saml_identity.items() if value
        }

    _reject_oversized_session_identity(session_user)
    return session_user


def _set_authenticated_user(
    request: Request,
    user_info: Any,
    *,
    application: str,
    authentication_expires_at: Optional[float] = None,
    **identity_overrides: Any,
) -> Dict[str, Any]:
    session_user = _build_auth_session_user(user_info, **identity_overrides)
    session_user["application"] = application
    if not identity_is_admitted(APPLICATION_ADMISSION, application, session_user):
        raise HTTPException(
            status_code=403,
            detail="Identity is not authorized for this application",
        )
    candidate_session = dict(request.session)
    for key in (
        "user",
        "session_id",
        "csrf_token",
        "saml_name_id",
        "saml_session_index",
        "saml_provider_id",
        "saml_request_id",
        "auth_issued_at",
        "auth_expires_at",
        "login_csrf_token",
    ):
        candidate_session.pop(key, None)
    candidate_session["user"] = session_user
    candidate_session["session_id"] = secrets.token_urlsafe(24)
    candidate_session["csrf_token"] = secrets.token_urlsafe(32)
    candidate_session["auth_issued_at"] = int(time.time())
    if authentication_expires_at is not None:
        if (
            not isinstance(authentication_expires_at, (int, float))
            or not math.isfinite(authentication_expires_at)
            or authentication_expires_at <= time.time()
        ):
            raise HTTPException(status_code=401, detail="Authentication has expired")
        candidate_session["auth_expires_at"] = float(authentication_expires_at)
    try:
        cookie_size = _signed_session_cookie_size(candidate_session)
    except (TypeError, ValueError) as exc:
        raise HTTPException(
            status_code=401,
            detail="Authenticated identity exceeds session limits",
        ) from exc
    if cookie_size > AUTH_SESSION_MAX_COOKIE_BYTES:
        raise HTTPException(
            status_code=401,
            detail="Authenticated identity exceeds session limits",
        )
    request.session.clear()
    request.session.update(candidate_session)
    return session_user


def _locally_validated_auth_session(request: Request):
    """Validate browser-carried session claims without touching shared state."""

    if (
        ENABLE_GOOGLE_AUTH
        or ENABLE_MICROSOFT_AUTH
        or ENABLE_USER_LOGIN
        or ENABLE_SAML_AUTH
    ):
        user_session = request.session.get("user") or {}
        if not isinstance(user_session, dict):
            _clear_auth_session(request)
            return None

        if user_session.get("session_version") != AUTH_SESSION_SCHEMA_VERSION:
            _clear_auth_session(request)
            return None

        email = user_session.get("email")
        if not isinstance(email, str) or not email.strip():
            _clear_auth_session(request)
            return None

        if user_session.get("is_authenticated") is not True:
            _clear_auth_session(request)
            return None

        session_id = request.session.get("session_id")
        if not isinstance(session_id, str) or not session_id:
            _clear_auth_session(request)
            return None
        issued_at = request.session.get("auth_issued_at")
        if (
            not isinstance(issued_at, (int, float))
            or issued_at > time.time() + 60
            or time.time() - issued_at > AUTH_SESSION_ABSOLUTE_MAX_AGE_SECONDS
        ):
            _clear_auth_session(request)
            return None
        auth_expires_at = request.session.get("auth_expires_at")
        if auth_expires_at is not None and (
            not isinstance(auth_expires_at, (int, float))
            or not math.isfinite(auth_expires_at)
            or auth_expires_at <= time.time()
        ):
            _clear_auth_session(request)
            return None

        # RC11 and older cookies contain a document-relative framework avatar.
        # Preserve its target when the document moves from /app to /app/.
        picture = user_session.get("picture")
        if isinstance(picture, str) and re.fullmatch(r"[A-Za-z_]\w*/appcode/profile\.png", picture):
            return {**user_session, "picture": "/" + picture}
        return user_session


async def require_auth(request: Request):
    """Authenticate locally, consulting optional shared revocation state safely."""

    if not (
        ENABLE_GOOGLE_AUTH
        or ENABLE_MICROSOFT_AUTH
        or ENABLE_USER_LOGIN
        or ENABLE_SAML_AUTH
    ):
        return {
            "email": "",
            "password": "",
            "picture": "appcode/profile.png",
            "auth_type": "noauth",
            "roles": [],
            "is_authenticated": False,
        }

    user = _locally_validated_auth_session(request)
    if user is None:
        return None

    # Signed browser sessions are the default and remain fully stateless. Only
    # a deliberately enabled shared revocation provider incurs a thread or gate.
    if USE_REDIS_INSTANCE == "true":
        session_id = request.session["session_id"]
        revoked = await _run_bounded_thread_stage(
            REMOTE_STORE_GATE,
            _session_is_revoked,
            session_id,
            timeout_seconds=REMOTE_STORE_TIMEOUT_SECONDS,
            unavailable_detail="Session revocation store is temporarily unavailable",
        )
        if revoked:
            _clear_auth_session(request)
            return None
    return user


async def verify_microapp_identity(request: Request, application: str) -> dict | None:
    """The verified caller of a live microapp BFF call, or None, checked as a BFF call is.

    Returns ``{"auth": "session" | "api_token", "user": ..., "token": ...}``.
    Runs inside ``with_session``.
    - A bearer token is checked here, as ``_authenticate_bff_api_token`` checks it.
    - Otherwise the session: expiry, revocation and the checks of ``require_auth``.
    - For either, the browser-request and CSRF checks also run here, because the
      worker skips them for a forwarded identity (docs/plan-host-verified-identity.md, D-3).
    """
    if request.headers.get("authorization", "").partition(" ")[0].lower() == "bearer":
        user = await _authenticate_bff_api_token(request, application)
        _validate_bff_browser_request(request)
        token: dict[str, Any] = {"scope": request.scope.get("pytincture.bff_api_token_scope")}
        client = request.scope.get("pytincture.api_client")
        if client is not None:
            # Only what the worker's method check needs, never the secret hash.
            token["api_client"] = {name: client[name] for name in ("client_id", "application", "grants")}
        return {"auth": "api_token", "user": user, "token": token}
    user = await _resolve_auth(request)
    if not isinstance(user, dict) or user.get("is_authenticated") is not True:
        return None
    _validate_bff_browser_request(request)
    _validate_csrf(request, user)
    return {"auth": "session", "user": user}


def _asserted_user(request: Request) -> dict | None:
    """The identity a live microapp host verified, set only by the worker's private wrapper.

    It is a scope key, which no client can set; ``pytincture.microapps.worker``
    sets it only after checking the host's per-worker token.
    """
    user = request.scope.get("pytincture.asserted_user")
    return user if isinstance(user, dict) else None


async def _resolve_auth(request: Request):
    """Resolve the authentication hook, including synchronous test/app overrides."""

    asserted = _asserted_user(request)
    if asserted is not None:
        return asserted
    user = require_auth(request)
    if inspect.isawaitable(user):
        user = await user
    return user


async def require_authenticated_user(request: Request):
    user = await _resolve_auth(request)
    if not user:
        raise HTTPException(status_code=401, detail="Authentication required")
    return user


def _request_origin(request: Request) -> str:
    if CANONICAL_ORIGIN:
        return CANONICAL_ORIGIN
    scheme = request.url.scheme
    host = request.headers.get("host", "")
    if TRUST_PROXY_HEADERS:
        scheme = request.headers.get("x-forwarded-proto", scheme).split(",", 1)[0]
        host = request.headers.get("x-forwarded-host", host).split(",", 1)[0]
    return f"{scheme}://{host}".rstrip("/")


def _validate_csrf(request: Request, user: Any) -> None:
    if request.scope.get("pytincture.mcp_user") is not None or request.scope.get("pytincture.bff_api_token"):
        return
    if _asserted_user(request) is not None:
        return  # The live microapp host checked CSRF before forwarding.
    if request.method in {"GET", "HEAD", "OPTIONS"}:
        return
    if not isinstance(user, dict) or user.get("is_authenticated") is not True:
        return
    expected = request.session.get("csrf_token", "")
    supplied = request.headers.get("x-csrf-token", "")
    if not expected or not supplied or not hmac.compare_digest(str(expected), supplied):
        raise HTTPException(status_code=403, detail="CSRF validation failed")
    origin = request.headers.get("origin")
    if origin and origin.rstrip("/") != _request_origin(request):
        raise HTTPException(status_code=403, detail="Origin validation failed")


def _issue_login_csrf_transaction(request: Request, application: str) -> str:
    token = secrets.token_urlsafe(32)
    request.session["login_csrf_token"] = {
        "application": application,
        "issued_at": int(time.time()),
        "token": token,
    }
    return token


def _validate_preauthentication_request(
    request: Request, supplied_token: str, application: str
) -> None:
    """Bind browser login posts to the page and exact initiating origin."""
    origin = request.headers.get("origin")
    fetch_site = request.headers.get("sec-fetch-site", "").strip().casefold()
    if origin is not None and origin.strip().rstrip("/") != _request_origin(request):
        raise HTTPException(status_code=403, detail="Origin validation failed")
    if fetch_site and fetch_site != "same-origin":
        raise HTTPException(status_code=403, detail="Fetch Metadata validation failed")
    transaction = request.session.pop("login_csrf_token", None)
    if not isinstance(transaction, dict):
        raise HTTPException(status_code=403, detail="Login CSRF validation failed")
    expected = transaction.get("token")
    expected_application = transaction.get("application")
    issued_at = transaction.get("issued_at")
    if (
        not isinstance(expected, str)
        or not expected
        or expected_application != application
        or not isinstance(issued_at, (int, float))
        or not math.isfinite(issued_at)
        or issued_at > time.time() + 60
        or time.time() - issued_at > AUTH_LOGIN_CSRF_TTL_SECONDS
        or not supplied_token
        or not hmac.compare_digest(expected, str(supplied_token))
    ):
        raise HTTPException(status_code=403, detail="Login CSRF validation failed")


def _validate_bff_browser_request(request: Request) -> None:
    """Reject drive-by browser calls while preserving trusted API clients.

    Browsers identify their initiating origin and fetch site. Non-browser
    clients commonly send neither header and remain supported, but supplying
    either header opts the request into strict browser validation.
    """
    if _asserted_user(request) is not None:
        return  # The live microapp host checked the browser request before forwarding.
    is_read_only = request.method in {"GET", "HEAD", "OPTIONS"}
    if not is_read_only:
        content_type = request.headers.get("content-type", "").partition(";")[0]
        if content_type.strip().casefold() != "application/json":
            raise HTTPException(
                status_code=415,
                detail="BFF requests require application/json",
            )

    origin = request.headers.get("origin")
    fetch_site = request.headers.get("sec-fetch-site")
    if origin is not None:
        normalized_origin = origin.strip().rstrip("/")
        if (
            not normalized_origin
            or normalized_origin.casefold() == "null"
            or normalized_origin != _request_origin(request)
        ):
            raise HTTPException(status_code=403, detail="Origin validation failed")

    if fetch_site is None:
        return
    normalized_fetch_site = fetch_site.strip().casefold()
    if normalized_fetch_site != "same-origin":
        raise HTTPException(status_code=403, detail="Fetch Metadata validation failed")
    if origin is None and not is_read_only:
        # A browser identifying itself through Fetch Metadata must also prove
        # the exact origin for a state-changing dispatcher request.
        raise HTTPException(status_code=403, detail="Origin validation failed")


async def _canonical_bff_arguments(
    request: Request,
    operation: Mapping[str, Any],
) -> BFFArguments:
    body = getattr(request.state, "bff_request_body", None)
    if body is None:
        body = await _buffer_bff_request_body(request)
    if request.method == "GET":
        if body:
            raise HTTPException(status_code=400, detail="GET BFF requests cannot have a body")
        arguments = BFFArguments((), {})
    else:
        limits = _bff_call_limits(request)
        if len(body) > limits.request_max_bytes:
            # A method that lowered its limit; the body was read under the global one.
            raise HTTPException(status_code=413, detail=limit_detail(
                "BFF_REQUEST_MAX_BYTES", limits.request_max_bytes, len(body), "request parsing"))
        try:
            arguments = parse_bff_body(
                body,
                parameters=operation.get("parameters", ()),
                max_bytes=limits.request_max_bytes,
                max_depth=limits.request_max_depth,
                max_items=limits.request_max_items,
            )
        except BFFRequestValidationError as exc:
            raise HTTPException(status_code=400, detail=exc.detail) from exc
    try:
        validate_bff_arguments(arguments, operation.get("parameters", ()))
    except BFFRequestValidationError as exc:
        raise HTTPException(status_code=400, detail=exc.detail) from exc
    return arguments


def _check_bff_content_length(request: Request, max_bytes: int) -> None:
    content_length = request.headers.get("content-length")
    if content_length:
        try:
            declared_length = int(content_length)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail="Invalid Content-Length") from exc
        if declared_length < 0:
            raise HTTPException(status_code=400, detail="Invalid Content-Length")
        if declared_length > max_bytes:
            raise HTTPException(status_code=413, detail=limit_detail("BFF_REQUEST_MAX_BYTES", max_bytes, declared_length, "Content-Length"))


async def _acquire_bff_ingress(request: Request) -> None:
    """Take this caller's upload slots; _release_bff_ingress gives them back."""
    peer = request.client.host if request.client is not None else "unknown"
    peer_key = str(peer)[:255]
    if not BFF_REQUEST_INGRESS_PEER_GATE.try_acquire(peer_key):
        raise HTTPException(
            status_code=429,
            detail=limit_detail("BFF_REQUEST_INGRESS_MAX_CONCURRENCY_PER_PEER", BFF_REQUEST_INGRESS_MAX_CONCURRENCY_PER_PEER, None, "admission"),
            headers={"Retry-After": "1"},
        )
    try:
        await BFF_REQUEST_INGRESS_GATE.acquire()
    except AdmissionRejected as exc:
        BFF_REQUEST_INGRESS_PEER_GATE.release(peer_key)
        raise HTTPException(
            status_code=503,
            detail=limit_detail("BFF_REQUEST_INGRESS_MAX_QUEUE" if exc.reason == "queue-full" else "BFF_REQUEST_INGRESS_QUEUE_TIMEOUT_SECONDS", BFF_REQUEST_INGRESS_MAX_QUEUE if exc.reason == "queue-full" else BFF_REQUEST_INGRESS_QUEUE_TIMEOUT_SECONDS, None, "admission"),
            headers={"Retry-After": "1"},
        ) from exc
    except BaseException:
        BFF_REQUEST_INGRESS_PEER_GATE.release(peer_key)
        raise
    request.state.bff_ingress_peer = peer_key


def _release_bff_ingress(request: Request) -> None:
    peer_key = getattr(request.state, "bff_ingress_peer", None)
    if peer_key is None:
        return
    request.state.bff_ingress_peer = None
    try:
        BFF_REQUEST_INGRESS_GATE.release()
    finally:
        BFF_REQUEST_INGRESS_PEER_GATE.release(peer_key)


async def _read_bff_request_body(request: Request, max_bytes: int, timeout_seconds: float) -> bytes:
    """Read one bounded body while holding the upload slots."""
    deadline = time.monotonic() + timeout_seconds
    body = bytearray()
    while True:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise HTTPException(status_code=408, detail=limit_detail("BFF_REQUEST_INGRESS_TIMEOUT_SECONDS", timeout_seconds, None, "request buffering"))
        try:
            message = await asyncio.wait_for(request.receive(), timeout=remaining)
        except asyncio.TimeoutError as exc:
            raise HTTPException(
                status_code=408,
                detail=limit_detail("BFF_REQUEST_INGRESS_TIMEOUT_SECONDS", timeout_seconds, None, "request buffering"),
            ) from exc
        message_type = message.get("type")
        if message_type == "http.disconnect":
            raise HTTPException(
                status_code=400,
                detail="Client disconnected while sending BFF request body",
            )
        if message_type != "http.request":
            continue
        chunk = message.get("body", b"")
        if len(body) + len(chunk) > max_bytes:
            raise HTTPException(
                status_code=413,
                detail=limit_detail("BFF_REQUEST_MAX_BYTES", max_bytes, len(body) + len(chunk), "request buffering"),
            )
        body.extend(chunk)
        if not message.get("more_body", False):
            break
    buffered = bytes(body)
    request.state.bff_request_body = buffered
    # Preserve Starlette's normal Request.body() caching contract for policy
    # hooks or other trusted application code that receives this Request.
    request._body = buffered
    request._stream_consumed = True
    return buffered


async def _buffer_bff_request_body(request: Request, limits: Optional[BFFCallLimits] = None) -> bytes:
    """Read one bounded BFF body before scarce execution admission."""

    buffered = getattr(request.state, "bff_request_body", None)
    if buffered is not None:
        return buffered
    max_bytes = BFF_REQUEST_MAX_BYTES if limits is None else limits.request_max_bytes
    timeout_seconds = (
        BFF_REQUEST_INGRESS_TIMEOUT_SECONDS if limits is None else limits.request_ingress_timeout_seconds
    )
    _check_bff_content_length(request, max_bytes)
    await _acquire_bff_ingress(request)
    try:
        return await _read_bff_request_body(request, max_bytes, timeout_seconds)
    finally:
        _release_bff_ingress(request)


async def _receive_bounded_request_body(
    request: Request,
    *,
    max_bytes: int,
    total_timeout_seconds: float,
    idle_timeout_seconds: float,
    state_attribute: str,
    label: str,
) -> bytes:
    """Buffer one request under independent total and between-chunk deadlines."""

    buffered = getattr(request.state, state_attribute, None)
    if buffered is not None:
        return buffered

    content_length = request.headers.get("content-length")
    if content_length:
        try:
            declared_length = int(content_length)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail="Invalid Content-Length") from exc
        if declared_length < 0:
            raise HTTPException(status_code=400, detail="Invalid Content-Length")
        if declared_length > max_bytes:
            raise HTTPException(status_code=413, detail=f"{label} is too large")

    deadline = time.monotonic() + total_timeout_seconds
    body = bytearray()
    while True:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise HTTPException(status_code=408, detail=f"{label} timed out")
        try:
            message = await asyncio.wait_for(
                request.receive(),
                timeout=min(remaining, idle_timeout_seconds),
            )
        except asyncio.TimeoutError as exc:
            raise HTTPException(status_code=408, detail=f"{label} timed out") from exc
        message_type = message.get("type")
        if message_type == "http.disconnect":
            raise HTTPException(
                status_code=400,
                detail=f"Client disconnected while sending {label.lower()}",
            )
        if message_type != "http.request":
            continue
        chunk = message.get("body", b"")
        if len(body) + len(chunk) > max_bytes:
            raise HTTPException(status_code=413, detail=f"{label} is too large")
        body.extend(chunk)
        if not message.get("more_body", False):
            break

    buffered = bytes(body)
    setattr(request.state, state_attribute, buffered)
    request._body = buffered
    request._stream_consumed = True
    return buffered


async def _require_auth_application(application: str) -> None:
    try:
        validate_application_name(application)
        await run_in_threadpool(
            stat_contained_file,
            get_modules_path(),
            f"{application}.py",
            max_bytes=APPCODE_MAX_FILE_BYTES,
        )
    except (OSError, UnsafePath, ValueError):
        raise HTTPException(status_code=404, detail="Application not found") from None


async def _buffer_auth_request_body(
    request: Request,
    application: str,
    *,
    expected_content_types: Set[str],
) -> bytes:
    """Validate and bound an unauthenticated login/ACS upload."""

    content_type = request.headers.get("content-type", "").partition(";")[0]
    if content_type.strip().casefold() not in expected_content_types:
        raise HTTPException(
            status_code=415,
            detail="Authentication request has an unsupported content type",
        )
    await _require_auth_application(application)

    peer = request.client.host if request.client is not None else "unknown"
    peer_key = str(peer)[:255]
    if not AUTH_REQUEST_INGRESS_PEER_GATE.try_acquire(peer_key):
        raise HTTPException(
            status_code=429,
            detail="Authentication upload concurrency exceeded",
            headers={"Retry-After": "1"},
        )
    try:
        await AUTH_REQUEST_INGRESS_GATE.acquire()
    except AdmissionRejected as exc:
        AUTH_REQUEST_INGRESS_PEER_GATE.release(peer_key)
        raise HTTPException(
            status_code=503,
            detail="Authentication upload capacity is temporarily exhausted",
            headers={"Retry-After": "1"},
        ) from exc
    except BaseException:
        AUTH_REQUEST_INGRESS_PEER_GATE.release(peer_key)
        raise

    try:
        return await _receive_bounded_request_body(
            request,
            max_bytes=MAX_REQUEST_BODY_BYTES,
            total_timeout_seconds=AUTH_REQUEST_INGRESS_TOTAL_TIMEOUT_SECONDS,
            idle_timeout_seconds=AUTH_REQUEST_INGRESS_IDLE_TIMEOUT_SECONDS,
            state_attribute="auth_request_body",
            label="Authentication request body",
        )
    finally:
        try:
            AUTH_REQUEST_INGRESS_GATE.release()
        finally:
            AUTH_REQUEST_INGRESS_PEER_GATE.release(peer_key)


def _release_bff_slot(request: Request) -> None:
    if getattr(request.state, "bff_slot_held", False):
        request.state.bff_slot_held = False
        BFF_ADMISSION_GATE.release()


def _requested_bff_operation(request: Request) -> Optional[Dict[str, Any]]:
    """The operation a classcall URL names, from the in-memory registry, or None.

    Admission runs before the request holds any slot or timeout, so this reads
    no files. The handler confirms the operation against its source later,
    inside the timed checks.
    """
    params = request.path_params
    if not {"application", "file_path", "class_name", "function_name"} <= params.keys():
        return None  # Not routed as a classcall (the MCP adapter).
    identifier = _normalize_file_identifier(params["file_path"])
    if not identifier:
        return None
    if not identifier.lower().endswith(".py"):
        identifier += ".py"
    return _BFF_REGISTRY_STATE.cached_operation(
        os.path.abspath(get_modules_path()), identifier,
        params["class_name"], params["function_name"],
    )


def _raises_upload_limits(limits: BFFCallLimits) -> bool:
    return (limits.request_max_bytes > BFF_REQUEST_MAX_BYTES
            or limits.request_ingress_timeout_seconds > BFF_REQUEST_INGRESS_TIMEOUT_SECONDS)


async def _take_bff_execution_slot(request: Request) -> None:
    try:
        await BFF_ADMISSION_GATE.acquire()
    except AdmissionRejected as exc:
        raise HTTPException(
            status_code=503,
            detail=limit_detail("BFF_MAX_QUEUE" if exc.reason == "queue-full" else "BFF_QUEUE_TIMEOUT_SECONDS", BFF_MAX_QUEUE if exc.reason == "queue-full" else BFF_QUEUE_TIMEOUT_SECONDS, None, "admission"),
            headers={"Retry-After": "1"},
        ) from exc
    request.state.bff_slot_held = True
    request.state.bff_admitted_at = time.monotonic()
    request.state.bff_deadline = request.state.bff_admitted_at + BFF_CALL_TIMEOUT_SECONDS


class _BodyNotYetRead(RuntimeError):
    pass


def _refuse_early_body_reads(request: Request) -> None:
    def refuse(*_args, **_kwargs):
        raise _BodyNotYetRead(
            "The BFF request body is read after authorization for methods with a raised upload limit"
        )
    request.body = refuse
    request.stream = refuse


async def _admit_raised_upload(request: Request) -> None:
    """After authorization: read the body under the method's limits, then admit."""
    for name in ("body", "stream"):
        request.__dict__.pop(name, None)
    limits = request.state.bff_limits
    try:
        await _read_bff_request_body(
            request, limits.request_max_bytes, limits.request_ingress_timeout_seconds)
    finally:
        _release_bff_ingress(request)
    await _take_bff_execution_slot(request)
    request.state.bff_deadline = request.state.bff_admitted_at + limits.call_timeout_seconds


async def _admit_bff_call(request: Request):
    # Slow clients must finish their bounded upload before consuming an
    # execution slot. This ingress deadline is intentionally separate from
    # the BFF call deadline, which begins only after admission.
    operation = _requested_bff_operation(request)
    limits = None if operation is None else BFF_LIMIT_POLICY.resolve(operation)
    if limits is not None and _raises_upload_limits(limits) and request.method != "GET":
        # A raised upload limit is only for callers who pass every check, so
        # the handler authorizes first and calls _admit_raised_upload. The
        # upload slots are held meanwhile, bounding callers in the checks.
        _check_bff_content_length(request, limits.request_max_bytes)
        await _acquire_bff_ingress(request)
        request.state.bff_raised_upload = True
        request.state.bff_admitted_at = time.monotonic()
        request.state.bff_deadline = request.state.bff_admitted_at + BFF_CALL_TIMEOUT_SECONDS
        _refuse_early_body_reads(request)
    else:
        # Lowered limits are safe to apply before authorization.
        await _buffer_bff_request_body(request, limits)
        await _take_bff_execution_slot(request)
    try:
        yield
    finally:
        _release_bff_ingress(request)
        if getattr(request.state, "bff_stream_owns_slot", False):
            return
        deferred = getattr(request.state, "bff_deferred_task", None)
        if deferred is not None and not deferred.done():
            deferred.add_done_callback(lambda _task: _release_bff_slot(request))
        else:
            _release_bff_slot(request)


def _bff_call_limits(request: Request) -> BFFCallLimits:
    """Return the resolved operation limits, or the global ones before lookup."""
    limits = getattr(request.state, "bff_limits", None)
    return BFF_LIMIT_POLICY.resolve({}) if limits is None else limits


def _apply_bff_call_limits(
    request: Request, operation: Mapping[str, Any]
) -> BFFCallLimits:
    """Switch an authorized call to its operation's limits."""
    limits = BFF_LIMIT_POLICY.resolve(operation)
    request.state.bff_limits = limits
    if "call_timeout_seconds" in operation.get("limits", {}):
        # Lookup ran under the global deadline; measure from admission.
        request.state.bff_deadline = (
            request.state.bff_admitted_at + limits.call_timeout_seconds
        )
    return limits


def _bff_call_timeout_detail(request: Request):
    limits = getattr(request.state, "bff_limits", None)
    timeout = BFF_CALL_TIMEOUT_SECONDS if limits is None else limits.call_timeout_seconds
    return limit_detail("BFF_CALL_TIMEOUT_SECONDS", timeout, None, "execution")


def _remaining_bff_seconds(request: Request) -> float:
    return max(0.0, request.state.bff_deadline - time.monotonic())


async def _wait_for_bff_worker_task(
    request: Request,
    task: asyncio.Task,
    *,
    timeout_detail: str,
):
    remaining = _remaining_bff_seconds(request)
    if remaining <= 0:
        request.state.bff_deferred_task = task
        raise HTTPException(status_code=504, detail=_bff_call_timeout_detail(request))
    try:
        return await asyncio.wait_for(asyncio.shield(task), timeout=remaining)
    except asyncio.TimeoutError as exc:
        # A Python thread cannot be killed safely. Keep its admission slot until
        # it actually exits so repeated timeouts cannot create unbounded work.
        request.state.bff_deferred_task = task
        raise HTTPException(status_code=504, detail=_bff_call_timeout_detail(request)) from exc


async def _run_bff_thread_stage(request: Request, function: Callable, *args, **kwargs):
    task = asyncio.create_task(run_in_threadpool(function, *args, **kwargs))
    return await _wait_for_bff_worker_task(
        request,
        task,
        timeout_detail=_bff_call_timeout_detail(request),
    )


def _run_async_callable(function: Callable, args: tuple, kwargs: dict):
    return asyncio.run(function(*args, **kwargs))


async def _run_bff_async_stage(
    request: Request,
    function: Callable,
    args: tuple,
    kwargs: dict,
    timeout_detail: str,
):
    if BFF_ASYNC_EXECUTION_MODE == "worker-thread":
        task = asyncio.create_task(
            run_in_threadpool(_run_async_callable, function, args, kwargs)
        )
        return await _wait_for_bff_worker_task(
            request,
            task,
            timeout_detail=_bff_call_timeout_detail(request),
        )
    try:
        return await asyncio.wait_for(
            function(*args, **kwargs),
            timeout=_remaining_bff_seconds(request),
        )
    except asyncio.TimeoutError as exc:
        raise HTTPException(status_code=504, detail=_bff_call_timeout_detail(request)) from exc


def _invoke_and_resolve_policy_hook(
    policy_hook: Callable,
    policy_arguments: dict[str, Any],
):
    result = policy_hook(**policy_arguments)
    if inspect.isawaitable(result):
        return asyncio.run(result)
    return result


def _bff_replay_subject(request: Request, user: Any) -> Optional[str]:
    if not isinstance(user, dict) or user.get("is_authenticated") is not True:
        return None
    session_id = request.session.get("session_id")
    if not isinstance(session_id, str) or not session_id:
        raise HTTPException(status_code=401, detail="Authentication required")
    return session_id


def _bff_replay_token_key(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def _register_bff_replay_client(request: Request, user: Any) -> Optional[Dict[str, Any]]:
    if not ENABLE_BFF_REPLAY_TOKENS:
        return None
    session_id = _bff_replay_subject(request, user)
    if session_id is None:
        return None
    key = secrets.token_bytes(32)
    # The capsule cannot slide with the session cookie, so bound it by the
    # session's hard end. Refills still require the live, matching session.
    issued_at = request.session.get("auth_issued_at")
    if not isinstance(issued_at, (int, float)):
        issued_at = time.time()
    expires_at = issued_at + AUTH_SESSION_ABSOLUTE_MAX_AGE_SECONDS
    descriptor = json.dumps(
        {
            "session_id": session_id,
            "key": base64.urlsafe_b64encode(key).decode("ascii"),
            "expires_at": expires_at,
        },
        separators=(",", ":"),
    ).encode("utf-8")
    capsule_key = hashlib.sha256(
        SAML_SECRET_KEY.encode("utf-8") + b"pytincture-bff-client-capsule-v1"
    ).digest()
    return {"capsule": _encrypt_opaque_envelope(capsule_key, descriptor), "key": key}


def _bff_replay_client_key(request: Request, session_id: str) -> bytes:
    capsule = request.headers.get("x-pytincture-client", "")
    capsule_key = hashlib.sha256(
        SAML_SECRET_KEY.encode("utf-8") + b"pytincture-bff-client-capsule-v1"
    ).digest()
    try:
        record = json.loads(_decrypt_opaque_envelope(capsule_key, capsule))
    except (ValueError, TypeError, json.JSONDecodeError, UnicodeDecodeError) as exc:
        raise HTTPException(status_code=409, detail="Browser state expired") from exc
    if (
        not isinstance(record, dict)
        or record.get("session_id") != session_id
        or float(record.get("expires_at", 0)) <= time.time()
    ):
        raise HTTPException(status_code=409, detail="Browser state expired")
    try:
        return base64.urlsafe_b64decode(str(record["key"]).encode("ascii"))
    except (KeyError, ValueError, TypeError) as exc:
        raise HTTPException(status_code=409, detail="Browser state expired") from exc


def _encrypt_opaque_envelope(key: bytes, plaintext: bytes) -> str:
    nonce = secrets.token_bytes(16)
    encrypted = bytearray()
    for offset in range(0, len(plaintext), 32):
        counter = (offset // 32).to_bytes(4, "big")
        stream = hmac.new(key, b"enc" + nonce + counter, hashlib.sha256).digest()
        encrypted.extend(
            value ^ stream[index]
            for index, value in enumerate(plaintext[offset:offset + 32])
        )
    ciphertext = bytes(encrypted)
    tag = hmac.new(key, b"tag" + nonce + ciphertext, hashlib.sha256).digest()[:16]
    return base64.urlsafe_b64encode(nonce + ciphertext + tag).decode("ascii").rstrip("=")


def _decrypt_opaque_envelope(key: bytes, encoded: str) -> bytes:
    if not encoded:
        raise ValueError("Missing envelope")
    padding = "=" * (-len(encoded) % 4)
    packed = base64.urlsafe_b64decode((encoded + padding).encode("ascii"))
    if len(packed) < 33:
        raise ValueError("Invalid envelope")
    nonce, ciphertext, supplied_tag = packed[:16], packed[16:-16], packed[-16:]
    expected_tag = hmac.new(
        key,
        b"tag" + nonce + ciphertext,
        hashlib.sha256,
    ).digest()[:16]
    if not hmac.compare_digest(supplied_tag, expected_tag):
        raise ValueError("Invalid envelope")
    plaintext = bytearray()
    for offset in range(0, len(ciphertext), 32):
        counter = (offset // 32).to_bytes(4, "big")
        stream = hmac.new(key, b"enc" + nonce + counter, hashlib.sha256).digest()
        plaintext.extend(
            value ^ stream[index]
            for index, value in enumerate(ciphertext[offset:offset + 32])
        )
    return bytes(plaintext)


def _encrypt_bff_replay_payload(key: bytes, tokens: List[str]) -> str:
    """Return an authenticated opaque envelope for the generated browser stub."""
    plaintext = json.dumps({"v": 1, "items": tokens}, separators=(",", ":")).encode("utf-8")
    return _encrypt_opaque_envelope(key, plaintext)


def _issue_bff_replay_tokens(session_id: str) -> List[str]:
    expires_at = time.time() + BFF_REPLAY_TOKEN_TTL_SECONDS
    issued: list[str] = []
    records: dict[str, dict[str, Any]] = {}
    while len(issued) < BFF_REPLAY_TOKEN_BATCH_SIZE:
        token = secrets.token_urlsafe(32)
        key = _bff_replay_token_key(token)
        if key in records:
            continue
        records[key] = {
            "session_id": session_id,
            "expires_at": expires_at,
        }
        issued.append(token)
    try:
        BFF_REPLAY_TOKEN_STORE.issue_batch(
            session_id,
            records,
            BFF_REPLAY_TOKEN_TTL_SECONDS,
        )
    except ReplayAdmissionRejected as exc:
        raise HTTPException(
            status_code=503,
            detail="BFF request-proof capacity is temporarily exhausted",
            headers={"Retry-After": "1"},
        ) from exc
    return issued


def _bff_replay_peer_key(request: Request) -> str:
    if request.client is None:
        return "unknown"
    return str(request.client.host)[:128]


def _admit_bff_replay_issuance(request: Request, session_id: str) -> None:
    checks = (
        (BFF_REPLAY_SESSION_ISSUE_LIMITER, session_id),
        (BFF_REPLAY_PEER_ISSUE_LIMITER, _bff_replay_peer_key(request)),
        (BFF_REPLAY_WORKER_ISSUE_LIMITER, "worker"),
    )
    allowed, retry_after = SlidingWindowRateLimiter.allow_all(checks)
    if not allowed:
        raise HTTPException(
            status_code=429,
            detail="BFF request-proof issuance rate exceeded",
            headers={"Retry-After": str(retry_after)},
        )


def _validate_bff_replay_token(request: Request, user: Any) -> None:
    if request.scope.get("pytincture.mcp_user") is not None or request.scope.get("pytincture.bff_api_token"):
        return
    if not ENABLE_BFF_REPLAY_TOKENS:
        return
    if _asserted_user(request) is not None:
        # Live microapp routes don't support request proofs: /_pytincture/state
        # isn't proxied, so their stubs never get tokens, and every signed-in
        # call was refused with 409. Off for them until that is built (#443, Q-2).
        return
    session_id = _bff_replay_subject(request, user)
    if session_id is None:
        return
    supplied = request.headers.get("x-pytincture-bff-token", "")
    if not supplied:
        raise HTTPException(
            status_code=409,
            detail="BFF request proof invalid or expired",
            headers={"X-Pytincture-Replay": "rejected"},
        )
    key = _bff_replay_token_key(supplied)
    token_record = BFF_REPLAY_TOKEN_STORE.consume(key, None)
    if (
        not isinstance(token_record, dict)
        or token_record.get("session_id") != session_id
        or float(token_record.get("expires_at", 0)) <= time.time()
    ):
        raise HTTPException(
            status_code=409,
            detail="BFF request proof invalid or expired",
            headers={"X-Pytincture-Replay": "rejected"},
        )


@app.post(
    "/_pytincture/state",
    operation_id="issueBffReplayTokens",
    include_in_schema=False,
)
async def issue_bff_replay_tokens(
    request: Request,
    user=Depends(require_authenticated_user),
):
    if not ENABLE_BFF_REPLAY_TOKENS:
        raise HTTPException(status_code=404, detail="Not found")
    _validate_csrf(request, user)
    session_id = _bff_replay_subject(request, user)
    if session_id is None:
        raise HTTPException(status_code=401, detail="Authentication required")
    _admit_bff_replay_issuance(request, session_id)
    client_key = _bff_replay_client_key(request, session_id)
    issued_tokens = await _run_bounded_thread_stage(
        REMOTE_STORE_GATE,
        _issue_bff_replay_tokens,
        session_id,
        timeout_seconds=REMOTE_STORE_TIMEOUT_SECONDS,
        unavailable_detail="BFF request-proof store is temporarily unavailable",
    )
    payload = _encrypt_bff_replay_payload(
        client_key,
        issued_tokens,
    )
    return Response(
        content=payload,
        media_type="application/octet-stream",
        headers={"Cache-Control": "no-store"},
    )

async def _admit_appcode_download(
    request: Request,
    application: str,
) -> Callable[[], None]:
    """Hold appcode capacity until the response completes or disconnects."""
    peer = request.client.host if request.client is not None else "unknown"
    peer_key = f"{peer}:{application}"
    if not APPCODE_DOWNLOAD_PEER_GATE.try_acquire(peer_key):
        raise HTTPException(
            status_code=429,
            detail="Appcode per-peer concurrency exceeded",
            headers={"Retry-After": "1"},
        )
    try:
        await APPCODE_DOWNLOAD_GATE.acquire()
    except AdmissionRejected as exc:
        APPCODE_DOWNLOAD_PEER_GATE.release(peer_key)
        raise HTTPException(
            status_code=503,
            detail="Appcode download capacity is temporarily exhausted",
            headers={"Retry-After": "1"},
        ) from exc
    except BaseException:
        APPCODE_DOWNLOAD_PEER_GATE.release(peer_key)
        raise

    released = False

    def release_once() -> None:
        nonlocal released
        if released:
            return
        released = True
        try:
            APPCODE_DOWNLOAD_GATE.release()
        finally:
            APPCODE_DOWNLOAD_PEER_GATE.release(peer_key)

    return release_once


def _build_appcode_with_admission(
    application: str,
    replay_client: Optional[Dict[str, Any]],
) -> io.BytesIO:
    if not APPCODE_BUILD_GATE.acquire(timeout=APPCODE_BUILD_QUEUE_TIMEOUT_SECONDS):
        raise HTTPException(
            status_code=503,
            detail="Appcode build capacity is temporarily exhausted",
            headers={"Retry-After": "1"},
        )
    try:
        return create_appcode_pkg_in_memory(
            "",
            "",
            application,
            replay_client=replay_client,
        )
    finally:
        APPCODE_BUILD_GATE.release()


async def _stream_appcode_buffer(
    file_like: io.BytesIO,
    on_finish: Callable[[], None],
):
    try:
        while True:
            chunk = file_like.read(64 * 1024)
            if not chunk:
                break
            yield chunk
    finally:
        file_like.close()
        on_finish()


@dataclass(frozen=True, slots=True)
class _PrebuiltAppcodeVerification:
    archive_metadata: Any
    manifest_identity: tuple[int, int, int, int, int]
    source_identities: tuple[tuple[str, tuple[int, int, int, int, int]], ...]
    directory_identities: tuple[tuple[str, tuple[int, int, int, int]], ...]


class _PrebuiltAppcodeVerificationCache:
    """Cache verified immutable bundles while watching every relevant input."""

    def __init__(self, max_entries: int):
        self.max_entries = max_entries
        self._entries: OrderedDict[str, _PrebuiltAppcodeVerification] = OrderedDict()
        self._lock = threading.Lock()

    def get(
        self,
        application: str,
        modules_root: str,
        prebuilt_root: str,
    ) -> Any | None:
        with self._lock:
            entry = self._entries.get(application)
        if entry is None:
            return None
        try:
            archive = stat_contained_file(
                prebuilt_root,
                f"{application}.pyt",
                max_bytes=APPCODE_CACHE_MAX_BYTES,
            )
            manifest = stat_contained_file(
                prebuilt_root,
                f"{application}.pyt.json",
                max_bytes=1024 * 1024,
            )
            current = (
                archive.identity == entry.archive_metadata.identity
                and manifest.identity == entry.manifest_identity
            )
            if current:
                current = all(
                    stat_contained_file(modules_root, path).identity == identity
                    for path, identity in entry.source_identities
                )
            if current:
                current = all(
                    _contained_directory_identity(modules_root, path) == identity
                    for path, identity in entry.directory_identities
                )
        except (OSError, UnsafePath):
            current = False
        with self._lock:
            if self._entries.get(application) is not entry:
                return None
            if not current:
                self._entries.pop(application, None)
                return None
            self._entries.move_to_end(application)
        return archive

    def put(self, application: str, entry: _PrebuiltAppcodeVerification) -> None:
        with self._lock:
            self._entries[application] = entry
            self._entries.move_to_end(application)
            while len(self._entries) > self.max_entries:
                self._entries.popitem(last=False)


def _contained_directory_identity(
    modules_root: str,
    relative_path: str,
) -> tuple[int, int, int, int]:
    root = canonical_root(modules_root)
    path = (
        root
        if not relative_path
        else resolve_contained_path(root, relative_path, require_file=False)
    )
    metadata = _stdlib_os.stat(path, follow_symlinks=False)
    return (
        metadata.st_dev,
        metadata.st_ino,
        metadata.st_mtime_ns,
        metadata.st_ctime_ns,
    )


def _verify_prebuilt_appcode(application: str) -> Any:
    modules_root = canonical_root(get_modules_path())
    cached = APPCODE_PREBUILT_VERIFICATION_CACHE.get(
        application, modules_root, APPCODE_PREBUILT_DIRECTORY
    )
    if cached is not None:
        return cached

    manifest_file = read_contained_file(
        APPCODE_PREBUILT_DIRECTORY,
        f"{application}.pyt.json",
        max_bytes=1024 * 1024,
    )
    try:
        manifest = json.loads(manifest_file.content)
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise UnsafePath("invalid prebuilt appcode manifest") from exc
    if not isinstance(manifest, dict) or manifest.get("schema") != 1:
        raise UnsafePath("invalid prebuilt appcode manifest")
    if manifest.get("application") != application:
        raise UnsafePath("prebuilt appcode application mismatch")
    if manifest.get("pytincture_version") != __version__:
        raise UnsafePath("prebuilt appcode framework version mismatch")
    raw_patterns = os.getenv("PYTINCTURE_BROWSER_FILES", "")
    if manifest.get("browser_files") != raw_patterns:
        raise UnsafePath("prebuilt appcode browser manifest is stale")

    source_files = manifest.get("source_files")
    if (
        not isinstance(source_files, list)
        or not source_files
        or len(source_files) > APPCODE_MAX_FILES
    ):
        raise UnsafePath("invalid prebuilt appcode source manifest")
    canonical_sources = json.dumps(
        source_files, sort_keys=True, separators=(",", ":")
    ).encode("utf-8")
    if not hmac.compare_digest(
        str(manifest.get("source_manifest_sha256") or ""),
        hashlib.sha256(canonical_sources).hexdigest(),
    ):
        raise UnsafePath("prebuilt appcode source manifest digest mismatch")

    secure_files: dict[str, Any] = {}
    scanned_directories: set[str] = set()
    selected = browser_package_files(
        application,
        modules_root,
        raw_patterns,
        max_files=APPCODE_MAX_FILES,
        _secure_files=secure_files,
        _max_file_bytes=APPCODE_MAX_FILE_BYTES,
        _max_directories=BFF_APPLICATION_GRAPH_MAX_DIRECTORIES,
        _max_scanned_files=BFF_APPLICATION_GRAPH_MAX_SCANNED_FILES,
        _scanned_directories=scanned_directories,
    )
    expected_paths: list[str] = []
    expected_hashes: dict[str, tuple[str, int]] = {}
    for item in source_files:
        if not isinstance(item, dict) or set(item) != {"path", "sha256", "size"}:
            raise UnsafePath("invalid prebuilt appcode source entry")
        if not isinstance(item["path"], str):
            raise UnsafePath("invalid prebuilt appcode source entry")
        path = normalize_relative_path(item["path"])
        digest = item["sha256"]
        size = item["size"]
        if (
            path in expected_hashes
            or not isinstance(digest, str)
            or not re.fullmatch(r"[a-f0-9]{64}", digest)
            or not isinstance(size, int)
            or isinstance(size, bool)
            or size < 0
            or size > APPCODE_MAX_FILE_BYTES
        ):
            raise UnsafePath("invalid prebuilt appcode source entry")
        expected_paths.append(path)
        expected_hashes[path] = (digest, size)
    selected_paths = {
        _stdlib_os.path.relpath(path, modules_root).replace(_stdlib_os.sep, "/")
        for path in selected
    }
    if selected_paths != set(expected_paths):
        raise UnsafePath("prebuilt appcode source set is stale")

    source_identities = []
    aggregate_bytes = 0
    for path in sorted(expected_paths):
        absolute = resolve_contained_path(modules_root, path)
        secure_file = secure_files.get(absolute)
        if secure_file is None:
            secure_file = read_contained_file(
                modules_root, path, max_bytes=APPCODE_MAX_FILE_BYTES
            )
        expected_digest, expected_size = expected_hashes[path]
        if (
            secure_file.size != expected_size
            or not hmac.compare_digest(secure_file.digest, expected_digest)
        ):
            raise UnsafePath("prebuilt appcode source digest mismatch")
        aggregate_bytes += secure_file.size
        if aggregate_bytes > APPCODE_MAX_TOTAL_BYTES:
            raise UnsafePath("prebuilt appcode source size limit exceeded")
        source_identities.append((path, secure_file.identity))

    archive_metadata = stat_contained_file(
        APPCODE_PREBUILT_DIRECTORY,
        f"{application}.pyt",
        max_bytes=APPCODE_CACHE_MAX_BYTES,
    )
    archive_handle = open_contained_file(
        APPCODE_PREBUILT_DIRECTORY,
        f"{application}.pyt",
        expected=archive_metadata,
        max_bytes=APPCODE_CACHE_MAX_BYTES,
    )
    try:
        archive_digest = hash_open_file(archive_handle)
    finally:
        archive_handle.close()
    if not hmac.compare_digest(
        str(manifest.get("archive_sha256") or ""), archive_digest
    ):
        raise UnsafePath("prebuilt appcode archive digest mismatch")

    directory_identities = []
    for directory in sorted(scanned_directories):
        relative = _stdlib_os.path.relpath(directory, modules_root).replace(
            _stdlib_os.sep, "/"
        )
        normalized = "" if relative == "." else normalize_relative_path(relative)
        directory_identities.append(
            (normalized, _contained_directory_identity(modules_root, normalized))
        )
    APPCODE_PREBUILT_VERIFICATION_CACHE.put(
        application,
        _PrebuiltAppcodeVerification(
            archive_metadata=archive_metadata,
            manifest_identity=manifest_file.identity,
            source_identities=tuple(source_identities),
            directory_identities=tuple(directory_identities),
        ),
    )
    return archive_metadata


def _verify_prebuilt_appcode_with_admission(application: str) -> Any:
    if not APPCODE_BUILD_GATE.acquire(timeout=APPCODE_BUILD_QUEUE_TIMEOUT_SECONDS):
        raise HTTPException(
            status_code=503,
            detail="Appcode verification capacity is temporarily exhausted",
            headers={"Retry-After": "1"},
        )
    try:
        return _verify_prebuilt_appcode(application)
    finally:
        APPCODE_BUILD_GATE.release()


def _appcode_response_headers(content_length: int) -> Dict[str, str]:
    return {
        "Content-Disposition": "attachment; filename=appcode.pyt",
        "Content-Length": str(content_length),
        "Cache-Control": "private, no-store",
        "Vary": "Cookie, Authorization",
    }


async def _prebuilt_appcode_response(
    application: str,
    release_download: Callable[[], None],
) -> BoundedStreamingResponse:
    relative_path = f"{application}.pyt"
    try:
        metadata = await run_in_threadpool(
            _verify_prebuilt_appcode_with_admission,
            application,
        )
        handle = await run_in_threadpool(
            open_contained_file,
            APPCODE_PREBUILT_DIRECTORY,
            relative_path,
            expected=metadata,
            max_bytes=APPCODE_CACHE_MAX_BYTES,
        )
    except (OSError, UnsafePath):
        raise HTTPException(
            status_code=503,
            detail="Required prebuilt appcode archive is unavailable",
        ) from None

    content = _stream_public_asset(handle, on_finish=release_download)

    async def close_unstarted_source() -> None:
        await _finish_public_asset_worker(handle, None, release_download)

    return BoundedStreamingResponse(
        content,
        media_type="application/zip",
        headers=_appcode_response_headers(metadata.size),
        max_seconds=APPCODE_DOWNLOAD_MAX_SECONDS,
        write_timeout_seconds=APPCODE_DOWNLOAD_WRITE_TIMEOUT_SECONDS,
        on_send_timeout=lambda _reason, _sent_bytes: release_download(),
        close_unstarted_source=close_unstarted_source,
    )


@app.get("/{application}/appcode/appcode.pyt", operation_id="downloadAppcodePackage", responses={200: {"description": "StreamingResponse (ZIP file stream, media_type=\"application/zip\")"}, 401: {"description": "HTTPException (if authentication fails when required)"}})
async def download_appcode(request: Request, application: str, user=Depends(require_authenticated_user)):
    try:
        validate_application_name(application)
    except ValueError:
        raise HTTPException(status_code=404, detail="Application not found")
    _assert_application_audience(user, application)
    replay_client = _register_bff_replay_client(request, user)
    release_download = await _admit_appcode_download(request, application)
    release_on_return = True
    try:
        # The deployment-built browser archive does not replace the backend
        # source. A real application entrypoint remains mandatory.
        await run_in_threadpool(
            stat_contained_file,
            get_modules_path(),
            f"{application}.py",
            max_bytes=APPCODE_MAX_FILE_BYTES,
        )
        if APPCODE_PREBUILT_DIRECTORY and replay_client is None:
            try:
                response = await _prebuilt_appcode_response(
                    application, release_download
                )
            except HTTPException:
                if REQUIRE_PREBUILT_APPCODE:
                    raise
            else:
                release_on_return = False
                return response
        elif REQUIRE_PREBUILT_APPCODE:
            raise HTTPException(
                status_code=503,
                detail="Required prebuilt appcode archive cannot carry session-specific replay state",
            )

        file_like = await run_in_threadpool(
            _build_appcode_with_admission,
            application,
            replay_client,
        )
        release_on_return = False
        return BoundedStreamingResponse(
            _stream_appcode_buffer(file_like, release_download),
            media_type="application/zip",
            headers=_appcode_response_headers(file_like.getbuffer().nbytes),
            max_seconds=APPCODE_DOWNLOAD_MAX_SECONDS,
            write_timeout_seconds=APPCODE_DOWNLOAD_WRITE_TIMEOUT_SECONDS,
            on_send_timeout=lambda _reason, _sent_bytes: release_download(),
            close_unstarted_source=lambda: _finish_appcode_buffer(
                file_like, release_download
            ),
        )
    except (OSError, UnsafePath):
        raise HTTPException(status_code=404, detail="Application not found") from None
    finally:
        if release_on_return:
            release_download()


async def _finish_appcode_buffer(
    file_like: io.BytesIO,
    on_finish: Callable[[], None],
) -> None:
    try:
        file_like.close()
    finally:
        on_finish()


# Browser Python and approved widget assets intentionally have same-origin
# application authority. This unauthenticated route is narrower: it exposes
# only assets owned by a real application, and active SVG receives a sandbox.
_DEFAULT_PUBLIC_ASSET_EXTENSIONS = {
    ".avif", ".bmp", ".css", ".gif", ".ico", ".jpeg", ".jpg", ".js",
    ".m4a", ".mp3", ".mp4", ".ogg", ".otf", ".png", ".svg", ".ttf",
    ".wav", ".webm", ".webmanifest", ".webp", ".woff", ".woff2",
}
_NEVER_PUBLIC_ASSET_EXTENSIONS = {".py", ".pyc", ".pyi", ".pyo", ".pyw"}


@dataclass(frozen=True, slots=True)
class _PublicAssetAuthorizationSnapshot:
    entrypoint_identity: tuple[int, int, int, int, int]
    configured_patterns: tuple[str, ...]
    browser_files: str
    favicon_assets: frozenset[str]
    directory_fingerprints: tuple[tuple[str, int, int, int, int], ...]


class _PublicAssetAuthorizationCache:
    """Bounded, disposable cache for one application's public asset policy."""

    def __init__(self, max_entries: int):
        if max_entries <= 0:
            raise ValueError("public asset authorization cache must be positive")
        self.max_entries = max_entries
        self._entries: OrderedDict[
            tuple[str, str, str, str], _PublicAssetAuthorizationSnapshot
        ] = OrderedDict()
        self._lock = threading.Lock()

    @staticmethod
    def _directories_are_current(
        fingerprints: tuple[tuple[str, int, int, int, int], ...],
    ) -> bool:
        for path, device, inode, modified_ns, changed_ns in fingerprints:
            try:
                metadata = os.stat(path, follow_symlinks=False)
            except OSError:
                return False
            if (
                metadata.st_dev,
                metadata.st_ino,
                metadata.st_mtime_ns,
                metadata.st_ctime_ns,
            ) != (device, inode, modified_ns, changed_ns):
                return False
        return True

    def get_or_create(
        self,
        key: tuple[str, str, str, str],
        entrypoint_identity: tuple[int, int, int, int, int],
        factory: Callable[[], _PublicAssetAuthorizationSnapshot],
    ) -> _PublicAssetAuthorizationSnapshot:
        with self._lock:
            snapshot = self._entries.get(key)
            if snapshot is not None:
                if (
                    snapshot.entrypoint_identity == entrypoint_identity
                    and self._directories_are_current(
                        snapshot.directory_fingerprints
                    )
                ):
                    self._entries.move_to_end(key)
                    return snapshot
                self._entries.pop(key, None)

            # Build under the cache lock so a cold burst cannot duplicate the
            # bounded read and AST parse for one application.
            snapshot = factory()
            self._entries[key] = snapshot
            self._entries.move_to_end(key)
            while len(self._entries) > self.max_entries:
                self._entries.popitem(last=False)
        return snapshot


def _directory_fingerprint(path: str) -> tuple[str, int, int, int, int]:
    metadata = os.stat(path, follow_symlinks=False)
    return (
        path,
        metadata.st_dev,
        metadata.st_ino,
        metadata.st_mtime_ns,
        metadata.st_ctime_ns,
    )


def _configured_public_asset_patterns(application: str) -> tuple[str, ...]:
    raw_patterns = os.getenv("PYTINCTURE_PUBLIC_ASSET_PATHS", "").strip()
    if not raw_patterns:
        return ()
    try:
        patterns = json.loads(raw_patterns)
    except json.JSONDecodeError:
        patterns = [value.strip() for value in raw_patterns.split(",") if value.strip()]

    if isinstance(patterns, dict):
        selected: list[str] = []
        for scope, scoped_patterns in patterns.items():
            if not isinstance(scope, str) or not isinstance(scoped_patterns, list) or any(
                not isinstance(pattern, str) for pattern in scoped_patterns
            ):
                raise RuntimeError(
                    "PYTINCTURE_PUBLIC_ASSET_PATHS mappings must contain lists of globs"
                )
            if scope in {"*", application}:
                selected.extend(scoped_patterns)
        return tuple(selected)

    if not isinstance(patterns, list) or any(
        not isinstance(pattern, str) for pattern in patterns
    ):
        raise RuntimeError(
            "PYTINCTURE_PUBLIC_ASSET_PATHS must be a list, mapping, or comma-separated globs"
        )
    # Lists and comma-separated values are the backwards-compatible shared scope.
    return tuple(patterns)


def _declared_app_asset_allowed(
    relative_path: str,
    snapshot: _PublicAssetAuthorizationSnapshot,
) -> bool:
    if not browser_asset_path_is_safe(relative_path):
        return False
    extension = os.path.splitext(relative_path)[1].lower()
    if extension in _NEVER_PUBLIC_ASSET_EXTENSIONS:
        return False

    configured_public = any(
        fnmatch.fnmatch(relative_path, pattern)
        for pattern in snapshot.configured_patterns
    )
    if configured_public:
        return True

    if relative_path in snapshot.favicon_assets and _is_favicon_asset(
        os.path.basename(relative_path)
    ):
        return True

    if extension not in _DEFAULT_PUBLIC_ASSET_EXTENSIONS:
        return False
    return configured_browser_asset_path_selected(
        relative_path,
        snapshot.browser_files,
    )


def _read_application_entrypoint(application: str, modules_root: str):
    try:
        return read_contained_file(
            modules_root,
            f"{application}.py",
            max_bytes=APPCODE_MAX_FILE_BYTES,
        )
    except (OSError, UnsafePath):
        raise HTTPException(status_code=404, detail="Asset not found") from None


def _public_asset_authorization_snapshot(
    application: str,
    modules_root: str,
) -> _PublicAssetAuthorizationSnapshot:
    public_patterns = os.getenv("PYTINCTURE_PUBLIC_ASSET_PATHS", "").strip()
    browser_files = os.getenv("PYTINCTURE_BROWSER_FILES", "")
    key = (modules_root, application, public_patterns, browser_files)
    try:
        entrypoint_metadata = stat_contained_file(
            modules_root,
            f"{application}.py",
            max_bytes=APPCODE_MAX_FILE_BYTES,
        )
    except (OSError, UnsafePath):
        raise HTTPException(status_code=404, detail="Asset not found") from None
    def build_snapshot() -> _PublicAssetAuthorizationSnapshot:
        entrypoint = _read_application_entrypoint(application, modules_root)
        try:
            entrypoint_source = decode_python_source(entrypoint.content)
        except (SyntaxError, UnicodeDecodeError):
            raise HTTPException(status_code=404, detail="Asset not found") from None
        try:
            favicon_assets = frozenset(
                find_app_favicon_assets(
                    entrypoint.path,
                    source_code=entrypoint_source,
                )
            )
        except OSError:
            favicon_assets = frozenset()

        directories = [modules_root]
        favicon_path = find_app_favicon(
            entrypoint.path,
            source_code=entrypoint_source,
        )
        if favicon_path:
            try:
                favicon_directory = resolve_contained_path(
                    modules_root,
                    favicon_path,
                    require_file=False,
                )
            except UnsafePath:
                pass
            else:
                directories.append(favicon_directory)
        try:
            directory_fingerprints = tuple(
                _directory_fingerprint(path) for path in dict.fromkeys(directories)
            )
        except OSError:
            directory_fingerprints = (_directory_fingerprint(modules_root),)

        return _PublicAssetAuthorizationSnapshot(
            entrypoint_identity=entrypoint.identity,
            configured_patterns=_configured_public_asset_patterns(application),
            browser_files=browser_files,
            favicon_assets=favicon_assets,
            directory_fingerprints=directory_fingerprints,
        )

    return PUBLIC_ASSET_AUTHORIZATION_CACHE.get_or_create(
        key,
        entrypoint_metadata.identity,
        build_snapshot,
    )


def _public_asset_response_headers(
    secure_file,
    relative_path: str,
    *,
    digest: str | None = None,
) -> Dict[str, str]:
    identity = ":".join(str(value) for value in secure_file.identity)
    headers = {
        "Content-Length": str(secure_file.size),
        "ETag": f'"{hashlib.sha256(identity.encode("ascii")).hexdigest()}"',
        "Last-Modified": formatdate(
            secure_file.modified_ns / 1_000_000_000, usegmt=True
        ),
    }
    if digest is not None:
        headers["X-Pytincture-SHA256"] = digest
    if os.path.splitext(relative_path)[1].lower() == ".svg":
        headers.update({
            "Content-Security-Policy": (
                "sandbox; default-src 'none'; style-src 'unsafe-inline'; "
                "img-src 'self' data:"
            ),
            "Cross-Origin-Resource-Policy": "same-origin",
        })
    return headers


def _resolve_public_asset(
    application: str,
    normalized: str,
    modules_root: str,
):
    """Authorize an asset and return metadata without reading its body."""
    if normalized.lower().endswith(".whl"):
        try:
            stat_contained_file(
                modules_root,
                f"{application}.py",
                max_bytes=APPCODE_MAX_FILE_BYTES,
            )
        except (OSError, UnsafePath):
            raise HTTPException(status_code=404, detail="Asset not found") from None
        asset_allowed = _application_widget_wheel_allowed(
            application, normalized, modules_root
        )
    else:
        snapshot = _public_asset_authorization_snapshot(application, modules_root)
        asset_allowed = _declared_app_asset_allowed(
            normalized,
            snapshot,
        )
    if not asset_allowed:
        raise HTTPException(status_code=404, detail="Asset not found")
    try:
        return stat_contained_file(modules_root, normalized)
    except (OSError, UnsafePath):
        raise HTTPException(status_code=404, detail="Asset not found") from None


def _request_etag_matches(request: Request, etag: str) -> bool:
    candidates = request.headers.get("if-none-match", "")
    return any(
        candidate.strip() in {"*", etag, f"W/{etag}"}
        for candidate in candidates.split(",")
    )


_DEFERRED_PUBLIC_ASSET_CLEANUPS: set[asyncio.Task] = set()


async def _finish_public_asset_worker(
    handle: SecureFileHandle,
    pending: asyncio.Task | None,
    on_finish: Callable[[], None] | None,
) -> None:
    if pending is not None:
        try:
            await pending
        except BaseException:
            pass
    try:
        await run_in_threadpool(handle.close)
    finally:
        if on_finish is not None:
            on_finish()


def _defer_public_asset_finish(
    handle: SecureFileHandle,
    pending: asyncio.Task | None,
    on_finish: Callable[[], None] | None,
) -> None:
    cleanup = asyncio.create_task(
        _finish_public_asset_worker(handle, pending, on_finish)
    )
    _DEFERRED_PUBLIC_ASSET_CLEANUPS.add(cleanup)
    cleanup.add_done_callback(_DEFERRED_PUBLIC_ASSET_CLEANUPS.discard)


async def _stream_public_asset(
    handle: SecureFileHandle,
    on_finish: Callable[[], None] | None = None,
):
    """Read a verified descriptor incrementally without blocking the event loop."""
    pending_read: asyncio.Task | None = None
    deferred_finish = False
    try:
        while True:
            pending_read = asyncio.create_task(
                run_in_threadpool(os.read, handle.descriptor, 64 * 1024)
            )
            try:
                chunk = await asyncio.shield(pending_read)
                pending_read = None
            except asyncio.CancelledError:
                _defer_public_asset_finish(handle, pending_read, on_finish)
                deferred_finish = True
                raise
            if not chunk:
                break
            yield chunk
    finally:
        if not deferred_finish:
            await _finish_public_asset_worker(handle, pending_read, on_finish)


async def _public_file_response(
    request: Request,
    root: str,
    relative_path: str,
    metadata,
    *,
    include_digest: bool = False,
    max_bytes: int | None = None,
    digest_cache: SecureFileDigestCache | None = None,
    on_finish: Callable[[], None] | None = None,
    max_seconds: float | None = None,
    write_timeout_seconds: float | None = None,
):
    finished = False

    def finish_once() -> None:
        nonlocal finished
        if finished:
            return
        finished = True
        if on_finish is not None:
            on_finish()

    media_type = mimetypes.guess_type(metadata.path)[0] or "application/octet-stream"
    cached_digest = digest_cache.get(metadata) if include_digest and digest_cache else None
    metadata_headers = _public_asset_response_headers(
        metadata,
        relative_path,
        digest=cached_digest,
    )
    release_on_return = True
    try:
        if _request_etag_matches(request, metadata_headers["ETag"]):
            return Response(
                status_code=304,
                headers=metadata_headers,
            )
        if request.method == "HEAD":
            return Response(
                content=b"",
                media_type=media_type,
                headers=metadata_headers,
            )

        handle = None
        try:
            handle = await run_in_threadpool(
                open_contained_file,
                root,
                relative_path,
                expected=metadata,
                max_bytes=max_bytes,
            )
            if include_digest:
                digest_function = (
                    digest_cache.get_or_hash
                    if digest_cache is not None
                    else hash_open_file
                )
                digest_task = asyncio.create_task(
                    run_in_threadpool(digest_function, handle)
                )
                try:
                    digest = await asyncio.shield(digest_task)
                except asyncio.CancelledError:
                    _defer_public_asset_finish(handle, digest_task, finish_once)
                    handle = None
                    release_on_return = False
                    raise
            else:
                digest = None
            headers = _public_asset_response_headers(
                handle.metadata,
                relative_path,
                digest=digest,
            )
        except (OSError, UnsafePath):
            if handle is not None:
                await run_in_threadpool(handle.close)
            raise HTTPException(status_code=404, detail="Asset not found") from None
        release_on_return = False
        content = _stream_public_asset(handle, on_finish=finish_once)

        async def close_unstarted_source() -> None:
            await _finish_public_asset_worker(handle, None, finish_once)

        return BoundedStreamingResponse(
            content,
            media_type=media_type,
            headers=headers,
            max_seconds=max_seconds or PUBLIC_ASSET_MAX_SECONDS,
            write_timeout_seconds=(
                write_timeout_seconds or PUBLIC_ASSET_WRITE_TIMEOUT_SECONDS
            ),
            on_send_timeout=lambda _reason, _sent_bytes: finish_once(),
            close_unstarted_source=close_unstarted_source,
        )
    finally:
        if release_on_return:
            finish_once()


async def _admit_public_asset(
    request: Request,
    application: str,
) -> Callable[[], None]:
    """Apply cheap per-peer and worker admission before filesystem work."""
    peer = request.client.host if request.client is not None else "unknown"
    allowed, retry_after = PUBLIC_ASSET_RATE_LIMITER.allow(
        f"{peer}:{application}"
    )
    if not allowed:
        raise HTTPException(
            status_code=429,
            detail="Public asset rate limit exceeded",
            headers={"Retry-After": str(retry_after)},
        )
    peer_key = f"{peer}:{application}"
    if not PUBLIC_ASSET_PEER_GATE.try_acquire(peer_key):
        raise HTTPException(
            status_code=429,
            detail="Public asset per-peer concurrency exceeded",
            headers={"Retry-After": "1"},
        )
    try:
        await PUBLIC_ASSET_GATE.acquire()
    except AdmissionRejected as exc:
        PUBLIC_ASSET_PEER_GATE.release(peer_key)
        raise HTTPException(
            status_code=503,
            detail="Public asset capacity is temporarily exhausted",
            headers={"Retry-After": "1"},
        ) from exc
    except BaseException:
        PUBLIC_ASSET_PEER_GATE.release(peer_key)
        raise

    released = False

    def release_once() -> None:
        nonlocal released
        if released:
            return
        released = True
        try:
            PUBLIC_ASSET_GATE.release()
        finally:
            PUBLIC_ASSET_PEER_GATE.release(peer_key)

    return release_once


def _application_widget_wheel_allowed(
    application: str,
    relative_path: str,
    modules_root: str,
) -> bool:
    """Allow only a root-level wheel for the widgetset detected for this app."""
    if "/" in relative_path or not relative_path.lower().endswith(".whl"):
        return False
    try:
        wheel_distribution, wheel_version, _build, _tags = parse_wheel_filename(
            relative_path
        )
    except InvalidWheelFilename:
        return False
    widget_spec = get_widgetset(application, modules_root)
    if WIDGET_TRUST_POLICY is not None:
        try:
            _trusted_widget_manifest(widget_spec)
        except WidgetTrustPolicyError:
            return False
    widget_distribution, separator, declared_version_text = widget_spec.partition("==")
    widget_distribution = widget_distribution.strip()
    if not widget_distribution:
        return False
    allowed_versions = set()
    if separator and declared_version_text.strip():
        try:
            allowed_versions.add(Version(declared_version_text.strip()))
        except InvalidVersion:
            return False
    if WIDGET_TRUST_POLICY is None:
        allowed_versions.add(DEVELOPMENT_WIDGET_VERSION)
    return (
        canonicalize_name(wheel_distribution)
        == canonicalize_name(widget_distribution)
        and wheel_version in allowed_versions
    )


@app.api_route(
    "/{application}/appcode/{asset_path:path}",
    methods=["GET", "HEAD"],
    include_in_schema=False,
)
async def public_app_asset(request: Request, application: str, asset_path: str):
    try:
        validate_application_name(application)
        normalized = normalize_relative_path(asset_path)
    except (UnsafePath, ValueError):
        raise HTTPException(status_code=404, detail="Asset not found")
    if any(part.startswith(".") for part in normalized.split("/")):
        raise HTTPException(status_code=404, detail="Asset not found")
    release_public_asset = await _admit_public_asset(request, application)
    release_on_return = True
    modules_root = os.path.realpath(get_modules_path())
    try:
        try:
            metadata = await run_in_threadpool(
                _resolve_public_asset,
                application,
                normalized,
                modules_root,
            )
        except (OSError, UnsafePath):
            raise HTTPException(status_code=404, detail="Asset not found")
        is_widget_wheel = normalized.lower().endswith(".whl")
        if not is_widget_wheel:
            if metadata.size > PUBLIC_ASSET_MAX_BYTES:
                raise HTTPException(
                    status_code=413,
                    detail="Public asset exceeds configured size limit",
                )
            response = await _public_file_response(
                request,
                modules_root,
                normalized,
                metadata,
                max_bytes=PUBLIC_ASSET_MAX_BYTES,
                on_finish=release_public_asset,
            )
            release_on_return = False
            return response
        if metadata.size > PUBLIC_WIDGET_WHEEL_MAX_BYTES:
            raise HTTPException(status_code=413, detail="Widget wheel exceeds configured size limit")
        peer = request.client.host if request.client is not None else "unknown"
        allowed, retry_after = PUBLIC_WIDGET_WHEEL_RATE_LIMITER.allow(
            f"{peer}:{application}"
        )
        if not allowed:
            raise HTTPException(
                status_code=429,
                detail="Widget wheel rate limit exceeded",
                headers={"Retry-After": str(retry_after)},
            )
        try:
            await PUBLIC_WIDGET_WHEEL_GATE.acquire()
        except AdmissionRejected as exc:
            raise HTTPException(
                status_code=503,
                detail="Widget wheel capacity is temporarily exhausted",
                headers={"Retry-After": "1"},
            ) from exc
        release_widget = True

        def release_wheel_and_public() -> None:
            nonlocal release_widget
            if release_widget:
                release_widget = False
                PUBLIC_WIDGET_WHEEL_GATE.release()
            release_public_asset()

        response = await _public_file_response(
            request,
            modules_root,
            normalized,
            metadata,
            include_digest=True,
            max_bytes=PUBLIC_WIDGET_WHEEL_MAX_BYTES,
            digest_cache=PUBLIC_WIDGET_WHEEL_DIGEST_CACHE,
            on_finish=release_wheel_and_public,
        )
        release_on_return = False
        return response
    finally:
        if release_on_return:
            release_public_asset()


async def _bounded_bff_result(
    request: Request,
    result: Any,
    *,
    return_raw: bool = False,
):
    limits = _bff_call_limits(request)
    if isinstance(result, Response):
        body = getattr(result, "body", None)
        if not isinstance(body, (bytes, bytearray)):
            raise HTTPException(
                status_code=500,
                detail="Unsupported BFF response type",
            )
        if len(body) > limits.result_max_bytes:
            raise HTTPException(status_code=413, detail=limit_detail("BFF_RESULT_MAX_BYTES", limits.result_max_bytes, len(body), "response body"))
        return result
    try:
        converted, payload = await _run_bff_thread_stage(
            request,
            prepare_bff_result,
            result,
            max_bytes=limits.result_max_bytes,
            max_depth=limits.result_max_depth,
            max_items=limits.result_max_items,
        )
    except BFFResultLimitExceeded as exc:
        raise HTTPException(status_code=413, detail=exc.detail) from exc
    if return_raw:
        return converted
    return Response(content=payload, media_type="application/json")


async def _refuse_oversized_stream(result: Any, limits: BFFCallLimits) -> None:
    """Refuse a streamed response that declares more bytes than its limit, before any body."""
    if not isinstance(result, StreamingResponse):
        return
    declared = declared_content_length(result)
    if declared is None or declared <= limits.stream_max_bytes:
        return
    close = getattr(result.body_iterator, "aclose", None)
    if callable(close):
        await close()
    if result.background is not None:
        # The task still runs, as it did when an oversized body was cut short:
        # it is often the cleanup for what the method prepared.
        try:
            await result.background()
        except Exception:
            logger.exception("Background task of a refused BFF stream failed")
    raise HTTPException(
        status_code=413,
        detail=limit_detail("BFF_STREAM_MAX_BYTES", limits.stream_max_bytes, declared, "streaming"),
    )


async def _open_stream_unless_disconnected(request: Request, open_stream: Callable[[], Awaitable[Any]]):
    """Open an isolated child's stream, cancelling it if the browser leaves first.

    The request body is already read, so the next ASGI message is the
    disconnect. MCP calls feed a fake disconnect after their body, so they are
    not watched.
    """
    if request.scope.get("pytincture.mcp_user") is not None:
        return await open_stream()

    async def disconnected() -> None:
        while (await request.receive()).get("type") != "http.disconnect":
            pass

    opening = asyncio.ensure_future(open_stream())
    watching = asyncio.ensure_future(disconnected())
    try:
        await asyncio.wait({opening, watching}, return_when=asyncio.FIRST_COMPLETED)
    except BaseException:
        watching.cancel()
        opening.cancel()
        opening.add_done_callback(_close_unwanted_stream)
        raise
    watching.cancel()
    if not opening.done():
        opening.cancel()
        await asyncio.wait({opening})
        _close_unwanted_stream(opening)
        raise HTTPException(status_code=400, detail="Client disconnected before the BFF stream started")
    return opening.result()


def _close_unwanted_stream(opening: asyncio.Future) -> None:
    # A stream that opened just as it was cancelled still holds a child.
    if not opening.cancelled() and opening.exception() is None:
        asyncio.ensure_future(opening.result().aclose())


def _isolated_bff_subject(request: Request, user: Any) -> str:
    identity: list[str]
    if isinstance(user, dict) and user.get("is_authenticated") is True:
        provider = str(
            user.get("auth_provider") or user.get("auth_type") or "authenticated"
        ).strip().casefold()
        issuer = str(user.get("issuer") or user.get("iss") or "").strip()
        tenant = str(
            user.get("tenant") or user.get("tenant_id") or user.get("tid") or ""
        ).strip().casefold()
        subject = str(user.get("subject") or user.get("sub") or "").strip()
        if subject:
            identity = ["subject", provider, issuer, tenant, subject]
        elif provider in {"local", "password", "user"}:
            email = str(user.get("email") or "").strip().casefold()
            identity = ["local-email", provider, email]
        else:
            # External identities without an immutable subject share a
            # conservative provider bucket instead of falling back to the
            # attacker-refreshable session id or mutable email address.
            identity = ["unidentified", provider, issuer, tenant]
    else:
        peer = request.client.host if request.client is not None else "unknown"
        identity = ["anonymous-peer", str(peer)[:128]]
    payload = _canonical_json_bytes(identity)
    return hmac.new(
        SAML_SECRET_KEY.encode("utf-8"),
        b"pytincture-isolated-fairness-v1\x00" + payload,
        hashlib.sha256,
    ).hexdigest()


@app.get("/{application}/classcall/{file_path:path}/{class_name}/{function_name}", operation_id="getApplicationClassCall", response_model=Any)
@app.post("/{application}/classcall/{file_path:path}/{class_name}/{function_name}", operation_id="postApplicationClassCall", response_model=Any)
@app.put("/{application}/classcall/{file_path:path}/{class_name}/{function_name}", operation_id="putApplicationClassCall", response_model=Any)
@app.patch("/{application}/classcall/{file_path:path}/{class_name}/{function_name}", operation_id="patchApplicationClassCall", response_model=Any)
@app.delete("/{application}/classcall/{file_path:path}/{class_name}/{function_name}", operation_id="deleteApplicationClassCall", response_model=Any)
async def class_call(
    file_path: str,
    class_name: str,
    function_name: str,
    request: Request,
    application: str,
    _admission=Depends(_admit_bff_call),
):
    try:
        validate_application_name(application)
    except ValueError:
        raise HTTPException(status_code=404, detail="Application not found")
    # Set only by a private microapp worker hop; browsers cannot supply it.
    # This request's task owns the context, so the value cannot leak.
    platform_permissions = request.scope.get("pytincture.platform_permissions")
    _set_platform_permissions(platform_permissions)

    # Determine if this call is allowed without auth.
    normalized_identifier = _normalize_file_identifier(file_path)
    if not normalized_identifier:
        raise HTTPException(status_code=400, detail="Invalid file path")

    request_identifier_with_ext = normalized_identifier
    if not request_identifier_with_ext.lower().endswith(".py"):
        request_identifier_with_ext += ".py"

    mcp_user = request.scope.get("pytincture.mcp_user")
    public_session_user = None
    if mcp_user is not None:
        user = mcp_user
    elif request.headers.get("authorization", "").partition(" ")[0].lower() == "bearer":
        user = await _authenticate_bff_api_token(
            request, application,
        )
    elif is_noauth_allowed(
        request_identifier_with_ext,
        class_name,
        function_name,
        application,
    ):
        if REQUIRE_PUBLIC_BFF_TOKEN:
            public_user = await _resolve_auth(request)
            if not isinstance(public_user, dict) or public_user.get("is_authenticated") is not True:
                raise HTTPException(status_code=401, detail="API token or browser sign-in required")
            _assert_application_audience(public_user, application)
            public_session_user = public_user
        user = "noauth"
    else:
        # Perform authentication check for calls not whitelisted for no-auth.
        user = await _resolve_auth(request)

    if not user:
        raise HTTPException(status_code=401, detail="Call not authorized")
    if request.scope.get("pytincture.api_client") is None:
        _assert_application_audience(user, application)

    modules_root = os.path.abspath(get_modules_path())
    fs_relative = request_identifier_with_ext.replace("/", os.sep)
    fs_relative = os.path.normpath(fs_relative)

    if fs_relative.startswith("..") or os.path.isabs(fs_relative) or os.path.splitdrive(fs_relative)[0]:
        raise HTTPException(status_code=400, detail="Invalid file path")

    if os.path.basename(fs_relative).startswith("."):
        raise HTTPException(status_code=400, detail="Invalid file name")

    # Reject an impossible registry target before discovering the application
    # graph. Invalid class/method probes must not trigger an AST/glob scan.
    # Admission used the in-memory registry; confirm the operation against its
    # source here, inside the timed checks. Its limits are applied below, so a
    # raised upload is read under the operation as it is now.
    operation = await _run_bff_thread_stage(
        request,
        _registered_bff_operation,
        modules_root,
        request_identifier_with_ext,
        class_name,
        function_name,
    )
    if operation is None:
        raise HTTPException(status_code=404, detail="BFF operation not exported")
    external = bool(operation.get("external"))
    public = _public_bff_operation(application, request_identifier_with_ext, class_name, function_name)
    api_client = request.scope.get("pytincture.api_client")
    if api_client is not None:
        permitted = external and api_clients.permits(
            api_client, request_identifier_with_ext, class_name, function_name,
        )
        structured_log(logger, logging.INFO, "bff.client.authorization",
            correlation_id=getattr(request.state, "correlation_id", ""),
            client_id=api_client["client_id"], application=application,
            module=request_identifier_with_ext, class_name=class_name,
            function_name=function_name, allowed=bool(permitted))
        if not permitted:
            raise HTTPException(status_code=403, detail="API client is not authorized for this method")
    elif request.scope.get("pytincture.bff_api_token"):
        if request.scope.get("pytincture.bff_api_token_scope") in {"external", "public"} and not (public or external):
            raise HTTPException(status_code=403, detail="Token is not authorized for this method")
        if public and not external:
            user = "noauth"
    elif external and mcp_user is None:
        # A source-level external declaration overrides any anonymous allowlist.
        # Keep ordinary app clients on their existing session + CSRF/proof flow.
        if not isinstance(user, dict) or user.get("is_authenticated") is not True:
            user = await _resolve_auth(request)
        if not isinstance(user, dict) or user.get("is_authenticated") is not True:
            raise HTTPException(status_code=401, detail="API token or browser sign-in required")
        _assert_application_audience(user, application)
    application_identifiers = await _run_bff_thread_stage(
        request,
        _application_bff_identifiers,
        application,
        modules_root,
    )
    if request_identifier_with_ext not in application_identifiers:
        raise HTTPException(
            status_code=404,
            detail="BFF operation not exported by this application",
        )
    limits = _apply_bff_call_limits(request, operation)
    module_file_path = str(operation.get("_source_path") or "")
    if not module_file_path:
        raise HTTPException(status_code=404, detail="BFF operation not exported")
    source_digest = str(operation.get("_source_digest") or "")
    structured_log(
        logger,
        logging.INFO,
        "bff.start",
        client_id=api_client["client_id"] if api_client is not None else None,
        correlation_id=getattr(request.state, "correlation_id", ""),
        module=request_identifier_with_ext,
        class_name=class_name,
        function_name=function_name,
        method=request.method,
    )
    allowed_methods = tuple(operation["http_methods"])
    if request.method not in allowed_methods:
        raise HTTPException(
            status_code=405,
            detail="HTTP method not allowed for this BFF operation",
            headers={"Allow": ", ".join(allowed_methods)},
        )

    _validate_bff_browser_request(request)
    _validate_csrf(request, public_session_user or user)
    raised_upload = getattr(request.state, "bff_raised_upload", False)
    if not raised_upload:
        arguments = await _canonical_bff_arguments(request, operation)
    await _run_bff_thread_stage(request, _validate_bff_replay_token, request, public_session_user or user)
    policy = operation.get("policy", {})
    policy_hook = await _run_bff_thread_stage(
        request, _configured_bff_policy_hook
    )
    if policy and policy_hook is None:
        raise RuntimeError(
            "A @bff_policy export requires BFF_POLICY_HOOK_PATH or set_bff_policy_hook()"
        )
    _enforce_declared_bff_policy(
        user,
        policy,
        application=application,
        function_name=function_name,
    )
    if policy_hook:
        policy_arguments = {
            "user": _coerce_policy_user(user),
            "policy": policy,
            "application": application,
            "class_name": class_name,
            "function_name": function_name,
            "module_path": request_identifier_with_ext,
            "request": request,
        }
        parameters = inspect.signature(policy_hook).parameters
        if not any(parameter.kind == inspect.Parameter.VAR_KEYWORD for parameter in parameters.values()):
            policy_arguments = {
                name: value for name, value in policy_arguments.items()
                if name in parameters and parameters[name].kind in {
                    inspect.Parameter.POSITIONAL_OR_KEYWORD, inspect.Parameter.KEYWORD_ONLY
                }
            }
        if inspect.iscoroutinefunction(policy_hook):
            policy_result = await _run_bff_async_stage(
                request,
                policy_hook,
                (),
                policy_arguments,
                "BFF policy timed out",
            )
        elif BFF_ASYNC_EXECUTION_MODE == "worker-thread":
            task = asyncio.create_task(
                run_in_threadpool(
                    _invoke_and_resolve_policy_hook,
                    policy_hook,
                    policy_arguments,
                )
            )
            policy_result = await _wait_for_bff_worker_task(
                request,
                task,
                timeout_detail=_bff_call_timeout_detail(request),
            )
        else:
            policy_result = await _run_bff_thread_stage(
                request, lambda: policy_hook(**policy_arguments)
            )
        if inspect.isawaitable(policy_result):
            try:
                policy_result = await asyncio.wait_for(
                    policy_result, timeout=_remaining_bff_seconds(request)
                )
            except asyncio.TimeoutError as exc:
                raise HTTPException(status_code=504, detail=_bff_call_timeout_detail(request)) from exc
        if policy_result is False:
            raise HTTPException(status_code=403, detail="BFF policy denied the operation")
        if policy_result is not None and policy_result is not True:
            raise RuntimeError("BFF policy hooks must return True, False, or None")

    if raised_upload:
        # Every check has passed: only now read the larger body.
        await _admit_raised_upload(request)
        arguments = await _canonical_bff_arguments(request, operation)
    args = arguments.args
    kwargs = arguments.kwargs

    def _as_streaming_response(result_obj, *, raw, media_type, child_stream=None):
        def log_stream_limit(violation):
            structured_log(
                logger, logging.WARNING, "bff.stream.limit_exceeded",
                correlation_id=getattr(request.state, "correlation_id", ""),
                setting=violation.setting, limit=violation.limit,
                observed=violation.observed, stage=violation.stage,
            )

        def log_stream_finish(reason, output_bytes):
            if child_stream is not None:
                # The child checks its own limits first and reports a crash
                # by failing; neither reaches the shared stream loop.
                if child_stream.failed:
                    reason = "failed"
                elif reason == "complete" and child_stream.limit_violation is not None:
                    violation = child_stream.limit_violation
                    reason = ("item-limit" if violation.setting.endswith("_MAX_ITEMS")
                              else "depth-limit" if violation.setting.endswith("_MAX_DEPTH")
                              else "byte-limit")
                    log_stream_limit(violation)
            timed_setting = {
                "timeout": ("BFF_STREAM_MAX_SECONDS", limits.stream_max_seconds),
                "idle-timeout": ("BFF_STREAM_IDLE_TIMEOUT_SECONDS", limits.stream_idle_timeout_seconds),
                "write-timeout": ("BFF_STREAM_WRITE_TIMEOUT_SECONDS", limits.stream_write_timeout_seconds),
            }.get(reason)
            if timed_setting:
                log_stream_limit(LimitViolation(timed_setting[0], timed_setting[1], None, "streaming"))
            structured_log(
                logger,
                logging.INFO,
                "bff.stream.finish",
                correlation_id=getattr(request.state, "correlation_id", ""),
                module=request_identifier_with_ext,
                class_name=class_name,
                function_name=function_name,
                reason=reason,
                output_bytes=output_bytes,
            )
            _release_bff_slot(request)

        response = as_streaming_response(
            result_obj,
            raw=raw,
            media_type=media_type,
            max_seconds=limits.stream_max_seconds,
            max_bytes=limits.stream_max_bytes,
            max_items=limits.stream_max_items,
            idle_timeout_seconds=limits.stream_idle_timeout_seconds,
            write_timeout_seconds=limits.stream_write_timeout_seconds,
            max_depth=limits.result_max_depth,
            on_limit=log_stream_limit,
            on_finish=log_stream_finish,
        )
        request.state.bff_stream_owns_slot = True
        return response

    if BFF_EXECUTION_MODE in {"isolated-process", "sandboxed-process"}:
        stream_spec = operation.get("stream", {})
        streaming_operation = bool(stream_spec.get("enabled"))
        invocation = IsolatedBFFInvocation(
            module_path=module_file_path,
            modules_root=modules_root,
            class_name=class_name,
            member_name=function_name,
            source_digest=source_digest,
            operation=operation,
            user=user,
            args=tuple(args),
            kwargs=dict(kwargs),
            subject=_isolated_bff_subject(request, user),
            platform_permissions=platform_permissions,
            wall_time_seconds=_remaining_bff_seconds(request),
            result_max_bytes=limits.result_max_bytes,
            result_max_depth=limits.result_max_depth,
            result_max_items=limits.result_max_items,
            stream_limits={
                "max_bytes": limits.stream_max_bytes,
                "max_items": limits.stream_max_items,
                "max_depth": limits.result_max_depth,
                "max_seconds": limits.stream_max_seconds,
            } if streaming_operation else None,
            raw=bool(stream_spec.get("raw", False)),
            cpu_seconds=limits.isolated_cpu_seconds,
        )
        try:
            if streaming_operation:
                child_stream = await _open_stream_unless_disconnected(
                    request, lambda: BFF_ISOLATED_EXECUTOR.open_stream(invocation))
                # The child serialized each record; forward its bytes as they are.
                return _as_streaming_response(
                    child_stream,
                    raw=True,
                    media_type=stream_spec.get("media_type") or "text/event-stream",
                    child_stream=child_stream,
                )
            payload = await _run_bff_thread_stage(
                request,
                BFF_ISOLATED_EXECUTOR.execute,
                invocation,
            )
        except IsolatedExecutionRejected as exc:
            raise HTTPException(
                status_code=503,
                detail=limit_detail("BFF_ISOLATED_MAX_PER_USER" if exc.reason == "per-user" else "BFF_ISOLATED_MAX_CONCURRENCY", BFF_ISOLATED_MAX_PER_USER if exc.reason == "per-user" else BFF_ISOLATED_MAX_CONCURRENCY, None, "admission"),
                headers={"Retry-After": "1"},
            ) from exc
        except IsolatedExecutionTimeout as exc:
            raise HTTPException(status_code=504, detail=_bff_call_timeout_detail(request)) from exc
        except BFFResultLimitExceeded as exc:
            raise HTTPException(status_code=413, detail=exc.detail) from exc
        except IsolatedCPULimitExceeded as exc:
            raise HTTPException(
                status_code=504,
                detail=limit_detail("BFF_ISOLATED_CPU_SECONDS", exc.cpu_seconds, None, "execution"),
            ) from exc
        except IsolatedExecutionFailed as exc:
            raise RuntimeError("Isolated BFF execution failed") from exc
        if request.scope.get("pytincture.return_raw_result"):
            return json.loads(payload)
        return Response(content=payload, media_type="application/json")

    def prepare_call():
        module = _load_source_module(
            module_file_path,
            class_name,
            expected_digest=source_digest or None,
        )
        cls = vars(module).get(class_name)
        try:
            verify_bff_runtime_export(
                cls,
                class_name=class_name,
                member_name=function_name,
                operation=operation,
                source_path=module_file_path,
            )
        except ValueError as exc:
            raise HTTPException(
                status_code=404,
                detail="BFF operation not exported",
            ) from exc
        instance = cls(_user=user)
        return getattr(instance, function_name)

    func = await _run_bff_thread_stage(request, prepare_call)

    # 3) Get the function
    function_obj = getattr(func, "__func__", func)
    is_streaming = getattr(function_obj, "_bff_streaming", False)
    streaming_raw = getattr(function_obj, "_bff_streaming_raw", False)
    streaming_media_type = getattr(function_obj, "_bff_streaming_media_type", "text/event-stream")
    is_async_gen_function = inspect.isasyncgenfunction(function_obj)
    is_coroutine_function = inspect.iscoroutinefunction(function_obj)

    if callable(func):

        # Execute the target callable
        if is_async_gen_function:
            if is_streaming:
                return _as_streaming_response(func(*args, **kwargs), raw=streaming_raw, media_type=streaming_media_type)

            async def collect_items():
                result = func(*args, **kwargs)
                collected_items = []
                collected_bytes = 0
                try:
                    async for item in result:
                        if len(collected_items) >= limits.result_max_items:
                            raise HTTPException(
                                status_code=413,
                                detail=limit_detail("BFF_RESULT_MAX_ITEMS", limits.result_max_items, len(collected_items) + 1, "async collection"),
                            )
                        try:
                            if BFF_ASYNC_EXECUTION_MODE == "worker-thread":
                                encoded_item = encode_bff_result(
                                    item,
                                    max_bytes=max(
                                        1,
                                        limits.result_max_bytes - collected_bytes,
                                    ),
                                    max_depth=limits.result_max_depth,
                                    max_items=limits.result_max_items,
                                )
                            else:
                                encoded_item = await _run_bff_thread_stage(
                                    request,
                                    encode_bff_result,
                                    item,
                                    max_bytes=max(
                                        1,
                                        limits.result_max_bytes - collected_bytes,
                                    ),
                                    max_depth=limits.result_max_depth,
                                    max_items=limits.result_max_items,
                                )
                        except BFFResultLimitExceeded as exc:
                            if (
                                exc.violation is not None
                                and exc.violation.setting == "BFF_RESULT_MAX_BYTES"
                            ):
                                # The encoder receives the remaining budget; report
                                # the configured total and total bytes observed.
                                exc = BFFResultLimitExceeded.limit(
                                    "BFF_RESULT_MAX_BYTES",
                                    limits.result_max_bytes,
                                    collected_bytes + exc.violation.observed,
                                    "async collection",
                                )
                            raise HTTPException(
                                status_code=413,
                                detail=exc.detail,
                            ) from exc
                        collected_bytes += len(encoded_item)
                        if collected_bytes > limits.result_max_bytes:
                            raise HTTPException(
                                status_code=413,
                                detail=limit_detail("BFF_RESULT_MAX_BYTES", limits.result_max_bytes, collected_bytes, "async collection"),
                            )
                        collected_items.append(item)
                finally:
                    close = getattr(result, "aclose", None)
                    if callable(close):
                        await close()
                return collected_items

            collected_items = await _run_bff_async_stage(
                request,
                collect_items,
                (),
                {},
                "BFF call timed out",
            )
            return await _bounded_bff_result(
                request,
                collected_items,
                return_raw=bool(request.scope.get("pytincture.return_raw_result")),
            )

        if is_coroutine_function:
            result = await _run_bff_async_stage(
                request,
                func,
                tuple(args),
                dict(kwargs),
                "BFF call timed out",
            )
        else:
            result = await _run_bff_thread_stage(request, func, *args, **kwargs)

        if is_streaming or isinstance(result, StreamingResponse):
            await _refuse_oversized_stream(result, limits)
            return _as_streaming_response(result, raw=streaming_raw, media_type=streaming_media_type)

        return await _bounded_bff_result(
            request,
            result,
            return_raw=bool(request.scope.get("pytincture.return_raw_result")),
        )

    return await _bounded_bff_result(
        request,
        func,
        return_raw=bool(request.scope.get("pytincture.return_raw_result")),
    )


async def _invoke_mcp_bff(spec: MCPToolSpec, arguments: Dict[str, Any]) -> Any:
    """Invoke one exact BFF export using a verified MCP bearer identity."""
    from fastmcp.server.dependencies import get_access_token

    token = get_access_token()
    if token is None:
        raise PermissionError("MCP authentication required")
    claims = dict(token.claims or {})
    subject = str(token.subject or token.client_id)
    user = {
        **claims,
        "email": str(claims.get("email") or subject),
        "subject": subject,
        "client_id": token.client_id,
        "roles": claims.get("roles", claims.get("role", [])),
        "scopes": list(token.scopes),
        "issuer": claims.get("iss"),
        "auth_type": "mcp",
        "auth_provider": "mcp",
        "is_authenticated": True,
        "session_version": AUTH_SESSION_SCHEMA_VERSION,
        "application": spec.application,
    }
    body = json.dumps({"args": [], "kwargs": arguments}, allow_nan=False).encode("utf-8")
    delivered = False

    async def receive():
        nonlocal delivered
        if delivered:
            return {"type": "http.disconnect"}
        delivered = True
        return {"type": "http.request", "body": body, "more_body": False}

    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": "POST",
        "scheme": "https",
        "path": f"/{spec.application}/classcall/{spec.module}/{spec.class_name}/{spec.method}",
        "raw_path": b"",
        "query_string": b"",
        "headers": [(b"content-type", b"application/json"), (b"host", b"mcp.internal")],
        "client": ("127.0.0.1", 0),
        "server": ("mcp.internal", 443),
        "app": app,
        "state": {},
        "session": {"user": user, "session_id": f"mcp:{subject}"},
        "pytincture.mcp_user": user,
        "pytincture.return_raw_result": True,
    }
    request = Request(scope, receive)
    admission = _admit_bff_call(request)
    await admission.__anext__()
    try:
        operation = await _run_bff_thread_stage(
            request,
            _registered_bff_operation,
            get_modules_path(),
            spec.module,
            spec.class_name,
            spec.method,
        )
        if operation is None:
            raise RuntimeError("Configured MCP BFF export is no longer available")
        allowed_methods = tuple(operation["http_methods"])
        method = "POST" if "POST" in allowed_methods else allowed_methods[0]
        if method == "GET" and arguments:
            raise RuntimeError("A GET-only MCP BFF tool cannot declare arguments")
        request.scope["method"] = method
        result = await class_call(
            spec.module,
            spec.class_name,
            spec.method,
            request,
            application=spec.application,
            _admission=None,
        )
        if isinstance(result, StreamingResponse):
            request.state.bff_stream_owns_slot = False
            raise RuntimeError("Streaming BFF methods cannot be exposed as MCP tools")
        return result
    finally:
        await admission.aclose()

ENABLE_BROWSER_LOGS = os.getenv("ENABLE_BROWSER_LOGS", "true").lower() == "true"
ALLOW_NOAUTH_BROWSER_LOGS = (
    os.getenv("ALLOW_NOAUTH_BROWSER_LOGS", "false").lower() == "true"
)
BROWSER_LOG_MAX_BYTES = int(os.getenv("BROWSER_LOG_MAX_BYTES", "4096"))
BROWSER_LOG_RATE_LIMIT_ATTEMPTS = int(
    os.getenv("BROWSER_LOG_RATE_LIMIT_ATTEMPTS", "60")
)
BROWSER_LOG_RATE_LIMIT_WINDOW_SECONDS = int(
    os.getenv("BROWSER_LOG_RATE_LIMIT_WINDOW_SECONDS", "60")
)
if min(
    BROWSER_LOG_MAX_BYTES,
    BROWSER_LOG_RATE_LIMIT_ATTEMPTS,
    BROWSER_LOG_RATE_LIMIT_WINDOW_SECONDS,
) <= 0:
    raise RuntimeError("browser log limits must be greater than zero")
BROWSER_LOG_RATE_LIMITER = SlidingWindowRateLimiter(
    BROWSER_LOG_RATE_LIMIT_ATTEMPTS,
    BROWSER_LOG_RATE_LIMIT_WINDOW_SECONDS,
)


class BrowserLogPayload(BaseModel):
    """Only the bounded diagnostic shape emitted by the browser runtime."""

    model_config = ConfigDict(extra="forbid")

    level: Literal["log", "warn", "error", "info", "debug"]
    message: str = Field(max_length=800)
    timestamp: str = Field(min_length=1, max_length=64)


def _unique_browser_log_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate browser log key")
        result[key] = value
    return result


def _browser_logging_available() -> bool:
    if not ENABLE_BROWSER_LOGS:
        return False
    authentication_enabled = any(
        (
            ENABLE_GOOGLE_AUTH,
            ENABLE_MICROSOFT_AUTH,
            ENABLE_USER_LOGIN,
            ENABLE_SAML_AUTH,
        )
    )
    return authentication_enabled or ALLOW_NOAUTH_BROWSER_LOGS


@app.post(
    "/logs",
    operation_id="postLogs",
    responses={
        200: {"description": "JSONResponse ({\"status\": \"ok\"})"},
        401: {"description": "HTTPException (if authentication fails)"},
    },
)
async def logs_endpoint(request: Request):
    if not _browser_logging_available():
        raise HTTPException(status_code=404, detail="Browser logging not enabled")
    _validate_bff_browser_request(request)
    allowed, retry_after = BROWSER_LOG_RATE_LIMITER.allow(
        _saml_acs_peer_key(request)
    )
    if not allowed:
        raise HTTPException(
            status_code=429,
            detail="Browser log rate limit exceeded",
            headers={"Retry-After": str(retry_after)},
        )
    user = await require_authenticated_user(request)
    _validate_csrf(request, user)
    content_length = request.headers.get("content-length")
    if content_length:
        try:
            if int(content_length) > BROWSER_LOG_MAX_BYTES:
                raise HTTPException(
                    status_code=413, detail="Browser log request is too large"
                )
        except ValueError as exc:
            raise HTTPException(
                status_code=400, detail="Invalid Content-Length"
            ) from exc
    body = await request.body()
    if not body or len(body) > BROWSER_LOG_MAX_BYTES:
        raise HTTPException(status_code=413, detail="Browser log request is too large")
    try:
        decoded = json.loads(
            body.decode("utf-8"),
            object_pairs_hook=_unique_browser_log_object,
        )
        payload = BrowserLogPayload.model_validate(decoded)
    except (UnicodeDecodeError, json.JSONDecodeError, ValidationError, ValueError) as exc:
        raise HTTPException(
            status_code=422, detail="Invalid browser log payload"
        ) from exc
    try:
        parsed_timestamp = datetime.fromisoformat(
            payload.timestamp.replace("Z", "+00:00")
        )
    except ValueError as exc:
        raise HTTPException(
            status_code=422, detail="Invalid browser log payload"
        ) from exc
    if parsed_timestamp.tzinfo is None:
        raise HTTPException(status_code=422, detail="Invalid browser log payload")

    structured_log(
        logger,
        logging.INFO,
        "browser.diagnostic",
        correlation_id=getattr(request.state, "correlation_id", ""),
        browser_level=payload.level,
        message_chars=len(payload.message),
    )
    return {"status": "ok"}


# ================
# GOOGLE OAUTH2 SETUP
# ================

ENABLE_GOOGLE_AUTH = os.getenv("ENABLE_GOOGLE_AUTH", "false").lower() == "true"
ENABLE_USER_LOGIN = os.getenv("ENABLE_USER_LOGIN", "false").lower() == "true"
ENABLE_SAML_AUTH = os.getenv("ENABLE_SAML_AUTH", "false").lower() == "true"
ENABLE_MICROSOFT_AUTH = os.getenv("ENABLE_MICROSOFT_AUTH", "false").lower() == "true"
ENABLE_DEV_EMAIL_LOGIN = os.getenv("ENABLE_DEV_EMAIL_LOGIN", "false").lower() == "true"
if REQUIRE_PUBLIC_BFF_TOKEN and not (
    ENABLE_BFF_API_TOKENS
    and (ENABLE_USER_LOGIN or ENABLE_GOOGLE_AUTH or ENABLE_MICROSOFT_AUTH or ENABLE_SAML_AUTH)
):
    raise RuntimeError("REQUIRE_PUBLIC_BFF_TOKEN requires ENABLE_BFF_API_TOKENS and a login provider")
ALLOW_DEVELOPMENT_AUTH_ORIGIN = os.getenv(
    "PYTINCTURE_ALLOW_DEVELOPMENT_AUTH_ORIGIN", "false"
).lower() == "true"
DEV_EMAIL_LOGIN_ONLY = bool(
    ENABLE_DEV_EMAIL_LOGIN
    and ENABLE_USER_LOGIN
    and not (ENABLE_GOOGLE_AUTH or ENABLE_MICROSOFT_AUTH or ENABLE_SAML_AUTH)
)

if ENABLE_DEV_EMAIL_LOGIN:
    if not ENABLE_USER_LOGIN:
        raise RuntimeError("ENABLE_DEV_EMAIL_LOGIN requires ENABLE_USER_LOGIN")
    if ENABLE_GOOGLE_AUTH or ENABLE_MICROSOFT_AUTH or ENABLE_SAML_AUTH:
        raise RuntimeError(
            "ENABLE_DEV_EMAIL_LOGIN cannot be combined with production authentication providers"
        )
    if TRUST_PROXY_HEADERS:
        raise RuntimeError("ENABLE_DEV_EMAIL_LOGIN cannot trust proxy headers")
    if ALLOWED_HOSTS and not all(
        _is_literal_loopback_host(host) for host in ALLOWED_HOSTS
    ):
        raise RuntimeError(
            "ENABLE_DEV_EMAIL_LOGIN allows only literal loopback allowed hosts"
        )
    if CANONICAL_ORIGIN and not _is_literal_loopback_origin(CANONICAL_ORIGIN):
        raise RuntimeError(
            "ENABLE_DEV_EMAIL_LOGIN allows only a literal loopback canonical origin"
        )


def _authentication_enabled() -> bool:
    return bool(
        ENABLE_GOOGLE_AUTH
        or ENABLE_MICROSOFT_AUTH
        or ENABLE_USER_LOGIN
        or ENABLE_SAML_AUTH
        or BFF_API_CLIENT_REGISTRY
    )

_configured_saml_secret = os.getenv("SAML_SECRET_KEY", "").strip()
_configured_legacy_secret = os.getenv("SECRET_KEY", "").strip()
SAML_SECRET_KEY = _configured_saml_secret or _configured_legacy_secret
if _authentication_enabled():
    if (
        not SAML_SECRET_KEY
        and ENABLE_DEV_EMAIL_LOGIN
        and DEV_EMAIL_LOGIN_ONLY
        and not BFF_API_CLIENT_REGISTRY
    ):
        SAML_SECRET_KEY = secrets.token_urlsafe(32)
        logger.warning(
            "Generated an ephemeral development session key; sessions will reset on restart"
        )
    elif len(SAML_SECRET_KEY) < 32 or len(set(SAML_SECRET_KEY)) < 8:
        raise RuntimeError(
            "Authentication requires SAML_SECRET_KEY with at least 32 random characters; "
            "generate one with `python -c \"import secrets; print(secrets.token_urlsafe(32))\"`"
        )
else:
    # An unauthenticated development service still gets an unpredictable cookie signer.
    SAML_SECRET_KEY = SAML_SECRET_KEY or secrets.token_urlsafe(32)

AUTH_SESSION_HTTPS_ONLY = os.getenv(
    "AUTH_SESSION_HTTPS_ONLY",
    "false" if DEV_EMAIL_LOGIN_ONLY else "true",
).lower() == "true"
# Cookies are scoped by host, not port: applications sharing a host need
# distinct names or each sign-in replaces the other's session.
AUTH_COOKIE_NAMESPACE = _PYTINCTURE_CONFIG.cookie_namespace
_COOKIE_PREFIX = (
    f"__Host-{AUTH_COOKIE_NAMESPACE}-"
    if AUTH_SESSION_HTTPS_ONLY
    else f"{AUTH_COOKIE_NAMESPACE}-dev-"
)
_SESSION_COOKIE = f"{_COOKIE_PREFIX}session"
_CSRF_COOKIE = f"{_COOKIE_PREFIX}csrf"

if ALLOW_DEVELOPMENT_AUTH_ORIGIN:
    if not _authentication_enabled():
        raise RuntimeError(
            "PYTINCTURE_ALLOW_DEVELOPMENT_AUTH_ORIGIN requires authentication"
        )
    if AUTH_SESSION_HTTPS_ONLY:
        raise RuntimeError(
            "PYTINCTURE_ALLOW_DEVELOPMENT_AUTH_ORIGIN requires AUTH_SESSION_HTTPS_ONLY=false"
        )
    if ALLOWED_HOSTS or CANONICAL_ORIGIN or TRUST_PROXY_HEADERS:
        raise RuntimeError(
            "Development auth origins cannot use production host/origin or proxy settings"
        )

if _authentication_enabled() and not (
    DEV_EMAIL_LOGIN_ONLY or ALLOW_DEVELOPMENT_AUTH_ORIGIN
):
    if not ALLOWED_HOSTS or any("*" in host for host in ALLOWED_HOSTS):
        raise RuntimeError(
            "Production authentication requires exact PYTINCTURE_ALLOWED_HOSTS"
        )
    if not CANONICAL_ORIGIN or urlsplit(CANONICAL_ORIGIN).scheme != "https":
        raise RuntimeError(
            "Production authentication requires an HTTPS PYTINCTURE_CANONICAL_ORIGIN"
        )
    if not AUTH_SESSION_HTTPS_ONLY:
        raise RuntimeError(
            "Production authentication requires AUTH_SESSION_HTTPS_ONLY=true"
        )

if TRUST_PROXY_HEADERS and (not ALLOWED_HOSTS or not CANONICAL_ORIGIN):
    raise RuntimeError(
        "PYTINCTURE_TRUST_PROXY_HEADERS requires allowed hosts and a canonical origin"
    )


if ENABLE_GOOGLE_AUTH or ENABLE_MICROSOFT_AUTH:
    try:
        from authlib.integrations.starlette_client import OAuth as _OAuth
        from authlib.integrations.starlette_client import OAuthError as _OAuthError
        from httpx import Timeout as _OAuthTimeout
        from httpx import TimeoutException as _OAuthTransportError
    except ImportError as exc:
        raise _optional_dependency_error("OAuth", "oauth", exc) from exc
    OAuth = _OAuth
    OAuthError = _OAuthError
    OAuthTransportError = _OAuthTransportError
    OAuthTimeout = _OAuthTimeout

if ENABLE_SAML_AUTH:
    try:
        from onelogin.saml2.auth import OneLogin_Saml2_Auth as _OneLogin_Saml2_Auth
        from onelogin.saml2.errors import (
            OneLogin_Saml2_ValidationError as _OneLogin_Saml2_ValidationError,
        )
        from onelogin.saml2.settings import (
            OneLogin_Saml2_Settings as _OneLogin_Saml2_Settings,
        )
    except ImportError as exc:
        raise _optional_dependency_error("SAML", "saml", exc) from exc
    OneLogin_Saml2_Auth = _OneLogin_Saml2_Auth
    OneLogin_Saml2_ValidationError = _OneLogin_Saml2_ValidationError
    OneLogin_Saml2_Settings = _OneLogin_Saml2_Settings

_previous_secret_value = os.getenv("AUTH_SESSION_PREVIOUS_SECRET_KEYS", "").strip()
if _previous_secret_value:
    try:
        AUTH_SESSION_PREVIOUS_SECRET_KEYS = json.loads(_previous_secret_value)
    except json.JSONDecodeError:
        AUTH_SESSION_PREVIOUS_SECRET_KEYS = [
            value.strip() for value in _previous_secret_value.split(",") if value.strip()
        ]
    if not isinstance(AUTH_SESSION_PREVIOUS_SECRET_KEYS, list) or any(
        not isinstance(value, str) or len(value) < 32 or len(set(value)) < 8
        for value in AUTH_SESSION_PREVIOUS_SECRET_KEYS
    ):
        raise RuntimeError("AUTH_SESSION_PREVIOUS_SECRET_KEYS must contain strong keys")
else:
    AUTH_SESSION_PREVIOUS_SECRET_KEYS = []

AUTH_SESSION_SCHEMA_VERSION = 2
AUTH_SESSION_MAX_AGE_SECONDS = int(os.getenv("AUTH_SESSION_MAX_AGE_SECONDS", "28800"))
if AUTH_SESSION_MAX_AGE_SECONDS <= 0:
    raise RuntimeError("AUTH_SESSION_MAX_AGE_SECONDS must be greater than zero")
AUTH_SESSION_ABSOLUTE_MAX_AGE_SECONDS = int(
    os.getenv("AUTH_SESSION_ABSOLUTE_MAX_AGE_SECONDS", "86400")
)
if AUTH_SESSION_ABSOLUTE_MAX_AGE_SECONDS < AUTH_SESSION_MAX_AGE_SECONDS:
    raise RuntimeError(
        "AUTH_SESSION_ABSOLUTE_MAX_AGE_SECONDS cannot be shorter than the idle lifetime"
    )
AUTH_SESSION_SAME_SITE = os.getenv("AUTH_SESSION_SAME_SITE", "lax").lower()
if AUTH_SESSION_SAME_SITE not in {"lax", "strict", "none"}:
    raise RuntimeError("AUTH_SESSION_SAME_SITE must be lax, strict, or none")
AUTH_SESSION_MAX_CLAIM_COUNT = int(
    os.getenv("AUTH_SESSION_MAX_CLAIM_COUNT", "32")
)
AUTH_SESSION_MAX_IDENTITY_BYTES = int(
    os.getenv("AUTH_SESSION_MAX_IDENTITY_BYTES", "2048")
)
AUTH_SESSION_MAX_COOKIE_BYTES = int(
    os.getenv("AUTH_SESSION_MAX_COOKIE_BYTES", "3800")
)
MAX_REQUEST_BODY_BYTES = int(os.getenv("MAX_REQUEST_BODY_BYTES", str(16 * 1024 * 1024)))
if MAX_REQUEST_BODY_BYTES <= 0:
    raise RuntimeError("MAX_REQUEST_BODY_BYTES must be greater than zero")
AUTH_REQUEST_INGRESS_MAX_CONCURRENCY = int(
    os.getenv("AUTH_REQUEST_INGRESS_MAX_CONCURRENCY", "64")
)
AUTH_REQUEST_INGRESS_MAX_CONCURRENCY_PER_PEER = int(
    os.getenv("AUTH_REQUEST_INGRESS_MAX_CONCURRENCY_PER_PEER", "8")
)
AUTH_REQUEST_INGRESS_MAX_QUEUE = int(
    os.getenv("AUTH_REQUEST_INGRESS_MAX_QUEUE", "128")
)
AUTH_REQUEST_INGRESS_QUEUE_TIMEOUT_SECONDS = float(
    os.getenv("AUTH_REQUEST_INGRESS_QUEUE_TIMEOUT_SECONDS", "1")
)
AUTH_REQUEST_INGRESS_TOTAL_TIMEOUT_SECONDS = float(
    os.getenv("AUTH_REQUEST_INGRESS_TOTAL_TIMEOUT_SECONDS", "30")
)
AUTH_REQUEST_INGRESS_IDLE_TIMEOUT_SECONDS = float(
    os.getenv("AUTH_REQUEST_INGRESS_IDLE_TIMEOUT_SECONDS", "10")
)
AUTH_LOGIN_RATE_LIMIT_ATTEMPTS = int(os.getenv("AUTH_LOGIN_RATE_LIMIT_ATTEMPTS", "20"))
AUTH_LOGIN_RATE_LIMIT_WINDOW_SECONDS = int(os.getenv("AUTH_LOGIN_RATE_LIMIT_WINDOW_SECONDS", "60"))
AUTH_LOGIN_EMAIL_MAX_CHARS = int(os.getenv("AUTH_LOGIN_EMAIL_MAX_CHARS", "320"))
AUTH_LOGIN_PASSWORD_MAX_CHARS = int(os.getenv("AUTH_LOGIN_PASSWORD_MAX_CHARS", "1024"))
AUTH_LOGIN_CSRF_TTL_SECONDS = int(os.getenv("AUTH_LOGIN_CSRF_TTL_SECONDS", "600"))
AUTH_PASSWORD_HASH_MAX_CONCURRENCY = int(os.getenv("AUTH_PASSWORD_HASH_MAX_CONCURRENCY", "2"))
AUTH_PASSWORD_HASH_QUEUE_TIMEOUT_SECONDS = float(
    os.getenv("AUTH_PASSWORD_HASH_QUEUE_TIMEOUT_SECONDS", "1")
)
AUTH_PASSWORD_HASH_TIMEOUT_SECONDS = float(
    os.getenv("AUTH_PASSWORD_HASH_TIMEOUT_SECONDS", "15")
)
if min(
    AUTH_LOGIN_RATE_LIMIT_ATTEMPTS,
    AUTH_LOGIN_RATE_LIMIT_WINDOW_SECONDS,
    AUTH_LOGIN_EMAIL_MAX_CHARS,
    AUTH_LOGIN_PASSWORD_MAX_CHARS,
    AUTH_LOGIN_CSRF_TTL_SECONDS,
    AUTH_SESSION_MAX_CLAIM_COUNT,
    AUTH_SESSION_MAX_IDENTITY_BYTES,
    AUTH_SESSION_MAX_COOKIE_BYTES,
    AUTH_REQUEST_INGRESS_MAX_CONCURRENCY,
    AUTH_REQUEST_INGRESS_MAX_CONCURRENCY_PER_PEER,
    AUTH_REQUEST_INGRESS_QUEUE_TIMEOUT_SECONDS,
    AUTH_REQUEST_INGRESS_TOTAL_TIMEOUT_SECONDS,
    AUTH_REQUEST_INGRESS_IDLE_TIMEOUT_SECONDS,
    AUTH_PASSWORD_HASH_MAX_CONCURRENCY,
    AUTH_PASSWORD_HASH_QUEUE_TIMEOUT_SECONDS,
    AUTH_PASSWORD_HASH_TIMEOUT_SECONDS,
) <= 0:
    raise RuntimeError("authentication resource limits must be greater than zero")
if AUTH_REQUEST_INGRESS_MAX_QUEUE < 0 or not all(
    math.isfinite(value)
    for value in (
        AUTH_REQUEST_INGRESS_QUEUE_TIMEOUT_SECONDS,
        AUTH_REQUEST_INGRESS_TOTAL_TIMEOUT_SECONDS,
        AUTH_REQUEST_INGRESS_IDLE_TIMEOUT_SECONDS,
    )
):
    raise RuntimeError("authentication ingress limits must be finite and valid")
if (
    AUTH_REQUEST_INGRESS_MAX_CONCURRENCY_PER_PEER
    > AUTH_REQUEST_INGRESS_MAX_CONCURRENCY
):
    raise RuntimeError(
        "AUTH_REQUEST_INGRESS_MAX_CONCURRENCY_PER_PEER cannot exceed "
        "AUTH_REQUEST_INGRESS_MAX_CONCURRENCY"
    )
AUTH_LOGIN_RATE_LIMITER = SlidingWindowRateLimiter(
    AUTH_LOGIN_RATE_LIMIT_ATTEMPTS,
    AUTH_LOGIN_RATE_LIMIT_WINDOW_SECONDS,
)
PASSWORD_HASH_GATE = AsyncAdmissionGate(
    AUTH_PASSWORD_HASH_MAX_CONCURRENCY,
    max(1, AUTH_PASSWORD_HASH_MAX_CONCURRENCY * 4),
    AUTH_PASSWORD_HASH_QUEUE_TIMEOUT_SECONDS,
)
AUTH_REQUEST_INGRESS_GATE = AsyncAdmissionGate(
    AUTH_REQUEST_INGRESS_MAX_CONCURRENCY,
    AUTH_REQUEST_INGRESS_MAX_QUEUE,
    AUTH_REQUEST_INGRESS_QUEUE_TIMEOUT_SECONDS,
)
AUTH_REQUEST_INGRESS_PEER_GATE = KeyedConcurrencyGate(
    AUTH_REQUEST_INGRESS_MAX_CONCURRENCY_PER_PEER,
    AUTH_REQUEST_INGRESS_MAX_CONCURRENCY + AUTH_REQUEST_INGRESS_MAX_QUEUE,
)
OAUTH_INITIATION_RATE_LIMIT_ATTEMPTS = int(
    os.getenv("OAUTH_INITIATION_RATE_LIMIT_ATTEMPTS", "1200")
)
OAUTH_CALLBACK_RATE_LIMIT_ATTEMPTS = int(
    os.getenv("OAUTH_CALLBACK_RATE_LIMIT_ATTEMPTS", "600")
)
OAUTH_RATE_LIMIT_WINDOW_SECONDS = int(
    os.getenv("OAUTH_RATE_LIMIT_WINDOW_SECONDS", "60")
)
OAUTH_EXCHANGE_MAX_CONCURRENCY = int(
    os.getenv("OAUTH_EXCHANGE_MAX_CONCURRENCY", "8")
)
OAUTH_EXCHANGE_MAX_QUEUE = int(os.getenv("OAUTH_EXCHANGE_MAX_QUEUE", "16"))
OAUTH_EXCHANGE_QUEUE_TIMEOUT_SECONDS = float(
    os.getenv("OAUTH_EXCHANGE_QUEUE_TIMEOUT_SECONDS", "1")
)
OAUTH_EXCHANGE_TIMEOUT_SECONDS = float(
    os.getenv("OAUTH_EXCHANGE_TIMEOUT_SECONDS", "15")
)
OAUTH_CONNECT_TIMEOUT_SECONDS = float(
    os.getenv("OAUTH_CONNECT_TIMEOUT_SECONDS", "5")
)
OAUTH_READ_TIMEOUT_SECONDS = float(os.getenv("OAUTH_READ_TIMEOUT_SECONDS", "10"))
OAUTH_WRITE_TIMEOUT_SECONDS = float(
    os.getenv("OAUTH_WRITE_TIMEOUT_SECONDS", "10")
)
OAUTH_POOL_TIMEOUT_SECONDS = float(os.getenv("OAUTH_POOL_TIMEOUT_SECONDS", "2"))
_OAUTH_TIMEOUT_VALUES = (
    OAUTH_EXCHANGE_QUEUE_TIMEOUT_SECONDS,
    OAUTH_EXCHANGE_TIMEOUT_SECONDS,
    OAUTH_CONNECT_TIMEOUT_SECONDS,
    OAUTH_READ_TIMEOUT_SECONDS,
    OAUTH_WRITE_TIMEOUT_SECONDS,
    OAUTH_POOL_TIMEOUT_SECONDS,
)
if min(
    OAUTH_INITIATION_RATE_LIMIT_ATTEMPTS,
    OAUTH_CALLBACK_RATE_LIMIT_ATTEMPTS,
    OAUTH_RATE_LIMIT_WINDOW_SECONDS,
    OAUTH_EXCHANGE_MAX_CONCURRENCY,
    OAUTH_EXCHANGE_QUEUE_TIMEOUT_SECONDS,
    OAUTH_EXCHANGE_TIMEOUT_SECONDS,
    OAUTH_CONNECT_TIMEOUT_SECONDS,
    OAUTH_READ_TIMEOUT_SECONDS,
    OAUTH_WRITE_TIMEOUT_SECONDS,
    OAUTH_POOL_TIMEOUT_SECONDS,
) <= 0 or OAUTH_EXCHANGE_MAX_QUEUE < 0 or not all(
    math.isfinite(value) for value in _OAUTH_TIMEOUT_VALUES
):
    raise RuntimeError("OAuth resource limits must be valid and positive")
OAUTH_INITIATION_RATE_LIMITER = SlidingWindowRateLimiter(
    OAUTH_INITIATION_RATE_LIMIT_ATTEMPTS,
    OAUTH_RATE_LIMIT_WINDOW_SECONDS,
)
OAUTH_CALLBACK_RATE_LIMITER = SlidingWindowRateLimiter(
    OAUTH_CALLBACK_RATE_LIMIT_ATTEMPTS,
    OAUTH_RATE_LIMIT_WINDOW_SECONDS,
)
OAUTH_EXCHANGE_GATE = AsyncAdmissionGate(
    OAUTH_EXCHANGE_MAX_CONCURRENCY,
    OAUTH_EXCHANGE_MAX_QUEUE,
    OAUTH_EXCHANGE_QUEUE_TIMEOUT_SECONDS,
)
BFF_CALL_TIMEOUT_SECONDS = float(os.getenv("BFF_CALL_TIMEOUT_SECONDS", "30"))
BFF_MAX_CONCURRENCY = int(os.getenv("BFF_MAX_CONCURRENCY", "32"))
BFF_MAX_QUEUE = int(os.getenv("BFF_MAX_QUEUE", "64"))
BFF_QUEUE_TIMEOUT_SECONDS = float(os.getenv("BFF_QUEUE_TIMEOUT_SECONDS", "2"))
BFF_REQUEST_INGRESS_TIMEOUT_SECONDS = float(
    os.getenv("BFF_REQUEST_INGRESS_TIMEOUT_SECONDS", "10")
)
BFF_REQUEST_INGRESS_MAX_CONCURRENCY = int(
    os.getenv("BFF_REQUEST_INGRESS_MAX_CONCURRENCY", "64")
)
BFF_REQUEST_INGRESS_MAX_CONCURRENCY_PER_PEER = int(
    os.getenv("BFF_REQUEST_INGRESS_MAX_CONCURRENCY_PER_PEER", "16")
)
BFF_REQUEST_INGRESS_MAX_QUEUE = int(
    os.getenv("BFF_REQUEST_INGRESS_MAX_QUEUE", "128")
)
BFF_REQUEST_INGRESS_QUEUE_TIMEOUT_SECONDS = float(
    os.getenv("BFF_REQUEST_INGRESS_QUEUE_TIMEOUT_SECONDS", "1")
)
BFF_REQUEST_MAX_BYTES = int(os.getenv("BFF_REQUEST_MAX_BYTES", str(8 * 1024 * 1024)))
BFF_REQUEST_MAX_DEPTH = int(os.getenv("BFF_REQUEST_MAX_DEPTH", "32"))
BFF_REQUEST_MAX_ITEMS = int(os.getenv("BFF_REQUEST_MAX_ITEMS", "100000"))
BFF_RESULT_MAX_BYTES = int(os.getenv("BFF_RESULT_MAX_BYTES", str(50 * 1024 * 1024)))
BFF_RESULT_MAX_DEPTH = int(os.getenv("BFF_RESULT_MAX_DEPTH", "32"))
BFF_RESULT_MAX_ITEMS = int(os.getenv("BFF_RESULT_MAX_ITEMS", "1000000"))
BFF_EXECUTION_MODE = os.getenv("BFF_EXECUTION_MODE", "trusted-thread").strip().lower()
BFF_ASYNC_EXECUTION_MODE = os.getenv(
    "BFF_ASYNC_EXECUTION_MODE", "event-loop"
).strip().lower()
REQUIRE_READONLY_MODULES_PATH = os.getenv(
    "PYTINCTURE_REQUIRE_READONLY_MODULES_PATH", "false"
).lower() == "true"
BFF_ISOLATED_MAX_CONCURRENCY = int(os.getenv("BFF_ISOLATED_MAX_CONCURRENCY", "8"))
BFF_ISOLATED_MAX_PER_USER = int(os.getenv("BFF_ISOLATED_MAX_PER_USER", "4"))
BFF_ISOLATED_CPU_SECONDS = float(os.getenv("BFF_ISOLATED_CPU_SECONDS", "30"))
BFF_ISOLATED_MEMORY_BYTES = int(
    os.getenv("BFF_ISOLATED_MEMORY_BYTES", str(1024 * 1024 * 1024))
)
BFF_STREAM_MAX_SECONDS = float(os.getenv("BFF_STREAM_MAX_SECONDS", "300"))
BFF_STREAM_MAX_BYTES = int(os.getenv("BFF_STREAM_MAX_BYTES", str(50 * 1024 * 1024)))
BFF_STREAM_MAX_ITEMS = int(os.getenv("BFF_STREAM_MAX_ITEMS", "1000000"))
BFF_STREAM_IDLE_TIMEOUT_SECONDS = float(os.getenv("BFF_STREAM_IDLE_TIMEOUT_SECONDS", "30"))
BFF_STREAM_WRITE_TIMEOUT_SECONDS = float(
    os.getenv("BFF_STREAM_WRITE_TIMEOUT_SECONDS", "30")
)
APPCODE_MAX_FILES = int(os.getenv("APPCODE_MAX_FILES", "512"))
APPCODE_MAX_FILE_BYTES = int(os.getenv("APPCODE_MAX_FILE_BYTES", str(4 * 1024 * 1024)))
APPCODE_MAX_TOTAL_BYTES = int(os.getenv("APPCODE_MAX_TOTAL_BYTES", str(32 * 1024 * 1024)))
APPCODE_CACHE_ENTRIES = int(os.getenv("APPCODE_CACHE_ENTRIES", "16"))
APPCODE_CACHE_MAX_BYTES = int(
    os.getenv("APPCODE_CACHE_MAX_BYTES", str(128 * 1024 * 1024))
)
APPCODE_CACHE_VALIDATION_TIMEOUT_SECONDS = float(
    os.getenv("APPCODE_CACHE_VALIDATION_TIMEOUT_SECONDS", "2")
)
BFF_APPLICATION_GRAPH_CACHE_ENTRIES = int(
    os.getenv("BFF_APPLICATION_GRAPH_CACHE_ENTRIES", "128")
)
BFF_APPLICATION_GRAPH_MAX_DIRECTORIES = int(
    os.getenv("BFF_APPLICATION_GRAPH_MAX_DIRECTORIES", "2048")
)
BFF_APPLICATION_GRAPH_MAX_SCANNED_FILES = int(
    os.getenv("BFF_APPLICATION_GRAPH_MAX_SCANNED_FILES", "51200")
)
APPCODE_BUILD_MAX_CONCURRENCY = int(os.getenv("APPCODE_BUILD_MAX_CONCURRENCY", "2"))
APPCODE_BUILD_QUEUE_TIMEOUT_SECONDS = float(
    os.getenv("APPCODE_BUILD_QUEUE_TIMEOUT_SECONDS", "1")
)
APPCODE_DOWNLOAD_MAX_CONCURRENCY = int(
    os.getenv("APPCODE_DOWNLOAD_MAX_CONCURRENCY", "32")
)
APPCODE_DOWNLOAD_MAX_CONCURRENCY_PER_PEER = int(
    os.getenv("APPCODE_DOWNLOAD_MAX_CONCURRENCY_PER_PEER", "8")
)
APPCODE_DOWNLOAD_MAX_QUEUE = int(
    os.getenv("APPCODE_DOWNLOAD_MAX_QUEUE", "64")
)
APPCODE_DOWNLOAD_QUEUE_TIMEOUT_SECONDS = float(
    os.getenv("APPCODE_DOWNLOAD_QUEUE_TIMEOUT_SECONDS", "1")
)
APPCODE_DOWNLOAD_MAX_SECONDS = float(
    os.getenv("APPCODE_DOWNLOAD_MAX_SECONDS", "300")
)
APPCODE_DOWNLOAD_WRITE_TIMEOUT_SECONDS = float(
    os.getenv("APPCODE_DOWNLOAD_WRITE_TIMEOUT_SECONDS", "30")
)
APPCODE_PREBUILT_DIRECTORY = os.getenv(
    "PYTINCTURE_APPCODE_PREBUILT_DIRECTORY", ""
).strip()
REQUIRE_PREBUILT_APPCODE = (
    os.getenv("PYTINCTURE_REQUIRE_PREBUILT_APPCODE", "false").lower() == "true"
)
PUBLIC_ASSET_AUTHORIZATION_CACHE_ENTRIES = int(
    os.getenv("PYTINCTURE_PUBLIC_ASSET_AUTHORIZATION_CACHE_ENTRIES", "128")
)
PUBLIC_ASSET_MAX_BYTES = int(
    os.getenv("PYTINCTURE_PUBLIC_ASSET_MAX_BYTES", str(64 * 1024 * 1024))
)
PUBLIC_ASSET_MAX_CONCURRENCY = int(
    os.getenv("PYTINCTURE_PUBLIC_ASSET_MAX_CONCURRENCY", "128")
)
PUBLIC_ASSET_MAX_CONCURRENCY_PER_PEER = int(
    os.getenv("PYTINCTURE_PUBLIC_ASSET_MAX_CONCURRENCY_PER_PEER", "64")
)
PUBLIC_ASSET_MAX_QUEUE = int(
    os.getenv("PYTINCTURE_PUBLIC_ASSET_MAX_QUEUE", "256")
)
PUBLIC_ASSET_QUEUE_TIMEOUT_SECONDS = float(
    os.getenv("PYTINCTURE_PUBLIC_ASSET_QUEUE_TIMEOUT_SECONDS", "1")
)
PUBLIC_ASSET_RATE_LIMIT_ATTEMPTS = int(
    os.getenv("PYTINCTURE_PUBLIC_ASSET_RATE_LIMIT_ATTEMPTS", "60000")
)
PUBLIC_ASSET_RATE_LIMIT_WINDOW_SECONDS = int(
    os.getenv("PYTINCTURE_PUBLIC_ASSET_RATE_LIMIT_WINDOW_SECONDS", "60")
)
PUBLIC_ASSET_MAX_SECONDS = float(
    os.getenv("PYTINCTURE_PUBLIC_ASSET_MAX_SECONDS", "300")
)
PUBLIC_ASSET_WRITE_TIMEOUT_SECONDS = float(
    os.getenv("PYTINCTURE_PUBLIC_ASSET_WRITE_TIMEOUT_SECONDS", "30")
)
PUBLIC_WIDGET_WHEEL_MAX_BYTES = int(
    os.getenv("PYTINCTURE_WIDGET_WHEEL_MAX_BYTES", str(64 * 1024 * 1024))
)
PUBLIC_WIDGET_WHEEL_DIGEST_CACHE_ENTRIES = int(
    os.getenv("PYTINCTURE_WIDGET_WHEEL_DIGEST_CACHE_ENTRIES", "32")
)
PUBLIC_WIDGET_WHEEL_MAX_CONCURRENCY = int(
    os.getenv("PYTINCTURE_WIDGET_WHEEL_MAX_CONCURRENCY", "4")
)
PUBLIC_WIDGET_WHEEL_MAX_QUEUE = int(
    os.getenv("PYTINCTURE_WIDGET_WHEEL_MAX_QUEUE", "8")
)
PUBLIC_WIDGET_WHEEL_QUEUE_TIMEOUT_SECONDS = float(
    os.getenv("PYTINCTURE_WIDGET_WHEEL_QUEUE_TIMEOUT_SECONDS", "1")
)
PUBLIC_WIDGET_WHEEL_RATE_LIMIT_ATTEMPTS = int(
    os.getenv("PYTINCTURE_WIDGET_WHEEL_RATE_LIMIT_ATTEMPTS", "120")
)
PUBLIC_WIDGET_WHEEL_RATE_LIMIT_WINDOW_SECONDS = int(
    os.getenv("PYTINCTURE_WIDGET_WHEEL_RATE_LIMIT_WINDOW_SECONDS", "60")
)
if min(
    BFF_CALL_TIMEOUT_SECONDS,
    BFF_MAX_CONCURRENCY,
    BFF_QUEUE_TIMEOUT_SECONDS,
    BFF_REQUEST_INGRESS_TIMEOUT_SECONDS,
    BFF_REQUEST_INGRESS_MAX_CONCURRENCY,
    BFF_REQUEST_INGRESS_MAX_CONCURRENCY_PER_PEER,
    BFF_REQUEST_INGRESS_QUEUE_TIMEOUT_SECONDS,
    BFF_REQUEST_MAX_BYTES,
    BFF_REQUEST_MAX_DEPTH,
    BFF_REQUEST_MAX_ITEMS,
    BFF_RESULT_MAX_BYTES,
    BFF_RESULT_MAX_DEPTH,
    BFF_RESULT_MAX_ITEMS,
    BFF_ISOLATED_MAX_CONCURRENCY,
    BFF_ISOLATED_MAX_PER_USER,
    BFF_ISOLATED_CPU_SECONDS,
    BFF_ISOLATED_MEMORY_BYTES,
    BFF_STREAM_MAX_SECONDS,
    BFF_STREAM_MAX_BYTES,
    BFF_STREAM_MAX_ITEMS,
    BFF_STREAM_IDLE_TIMEOUT_SECONDS,
    BFF_STREAM_WRITE_TIMEOUT_SECONDS,
    APPCODE_MAX_FILES,
    APPCODE_MAX_FILE_BYTES,
    APPCODE_MAX_TOTAL_BYTES,
    APPCODE_CACHE_ENTRIES,
    APPCODE_CACHE_MAX_BYTES,
    APPCODE_CACHE_VALIDATION_TIMEOUT_SECONDS,
    BFF_APPLICATION_GRAPH_CACHE_ENTRIES,
    BFF_APPLICATION_GRAPH_MAX_DIRECTORIES,
    BFF_APPLICATION_GRAPH_MAX_SCANNED_FILES,
    APPCODE_BUILD_MAX_CONCURRENCY,
    APPCODE_BUILD_QUEUE_TIMEOUT_SECONDS,
    APPCODE_DOWNLOAD_MAX_CONCURRENCY,
    APPCODE_DOWNLOAD_MAX_CONCURRENCY_PER_PEER,
    APPCODE_DOWNLOAD_QUEUE_TIMEOUT_SECONDS,
    APPCODE_DOWNLOAD_MAX_SECONDS,
    APPCODE_DOWNLOAD_WRITE_TIMEOUT_SECONDS,
    PUBLIC_ASSET_AUTHORIZATION_CACHE_ENTRIES,
    PUBLIC_ASSET_MAX_BYTES,
    PUBLIC_ASSET_MAX_CONCURRENCY,
    PUBLIC_ASSET_MAX_CONCURRENCY_PER_PEER,
    PUBLIC_ASSET_QUEUE_TIMEOUT_SECONDS,
    PUBLIC_ASSET_RATE_LIMIT_ATTEMPTS,
    PUBLIC_ASSET_RATE_LIMIT_WINDOW_SECONDS,
    PUBLIC_ASSET_MAX_SECONDS,
    PUBLIC_ASSET_WRITE_TIMEOUT_SECONDS,
    PUBLIC_WIDGET_WHEEL_MAX_BYTES,
    PUBLIC_WIDGET_WHEEL_DIGEST_CACHE_ENTRIES,
    PUBLIC_WIDGET_WHEEL_MAX_CONCURRENCY,
    PUBLIC_WIDGET_WHEEL_QUEUE_TIMEOUT_SECONDS,
    PUBLIC_WIDGET_WHEEL_RATE_LIMIT_ATTEMPTS,
    PUBLIC_WIDGET_WHEEL_RATE_LIMIT_WINDOW_SECONDS,
) <= 0:
    raise RuntimeError("BFF timeout and stream limits must be greater than zero")
if not math.isfinite(APPCODE_CACHE_VALIDATION_TIMEOUT_SECONDS):
    raise RuntimeError("APPCODE_CACHE_VALIDATION_TIMEOUT_SECONDS must be finite")
if BFF_MAX_QUEUE < 0:
    raise RuntimeError("BFF_MAX_QUEUE cannot be negative")
if BFF_REQUEST_INGRESS_MAX_QUEUE < 0:
    raise RuntimeError("BFF_REQUEST_INGRESS_MAX_QUEUE cannot be negative")
if APPCODE_DOWNLOAD_MAX_QUEUE < 0:
    raise RuntimeError("APPCODE_DOWNLOAD_MAX_QUEUE cannot be negative")
if (
    APPCODE_DOWNLOAD_MAX_CONCURRENCY_PER_PEER
    > APPCODE_DOWNLOAD_MAX_CONCURRENCY
):
    raise RuntimeError(
        "APPCODE_DOWNLOAD_MAX_CONCURRENCY_PER_PEER cannot exceed "
        "APPCODE_DOWNLOAD_MAX_CONCURRENCY"
    )
if (
    BFF_REQUEST_INGRESS_MAX_CONCURRENCY_PER_PEER
    > BFF_REQUEST_INGRESS_MAX_CONCURRENCY
):
    raise RuntimeError(
        "BFF_REQUEST_INGRESS_MAX_CONCURRENCY_PER_PEER cannot exceed "
        "BFF_REQUEST_INGRESS_MAX_CONCURRENCY"
    )
if PUBLIC_ASSET_MAX_QUEUE < 0:
    raise RuntimeError("PYTINCTURE_PUBLIC_ASSET_MAX_QUEUE cannot be negative")
if PUBLIC_WIDGET_WHEEL_MAX_QUEUE < 0:
    raise RuntimeError("PYTINCTURE_WIDGET_WHEEL_MAX_QUEUE cannot be negative")
if BFF_EXECUTION_MODE not in {"trusted-thread", "isolated-process", "sandboxed-process"}:
    raise RuntimeError("BFF_EXECUTION_MODE must be trusted-thread, isolated-process or sandboxed-process")
BFF_SANDBOX_SCRATCH_PATH = os.getenv("BFF_SANDBOX_SCRATCH_PATH") or None
BFF_SANDBOX_POLICY = os.getenv("BFF_SANDBOX_POLICY") or None
BFF_SANDBOX_IMPORT_PATHS = os.getenv("BFF_SANDBOX_IMPORT_PATHS") or None


def _positive_int_setting(name: str, default: int) -> int:
    raw = os.getenv(name, str(default))
    try:
        value = int(raw)
    except ValueError:
        raise RuntimeError(f"{name} must be a positive integer") from None
    if value <= 0:
        raise RuntimeError(f"{name} must be a positive integer")
    return value


BFF_SANDBOX_SCRATCH_MAX_BYTES = _positive_int_setting("BFF_SANDBOX_SCRATCH_MAX_BYTES", 128 * 1024 * 1024)
BFF_SANDBOX_SCRATCH_MAX_FILES = _positive_int_setting("BFF_SANDBOX_SCRATCH_MAX_FILES", 10_000)
if BFF_EXECUTION_MODE == "sandboxed-process" and not BFF_SANDBOX_SCRATCH_PATH:
    raise RuntimeError("BFF_EXECUTION_MODE=sandboxed-process requires BFF_SANDBOX_SCRATCH_PATH")
if BFF_ISOLATED_MAX_PER_USER > BFF_ISOLATED_MAX_CONCURRENCY:
    raise RuntimeError("BFF_ISOLATED_MAX_PER_USER cannot exceed isolated concurrency")
BFF_ADMISSION_GATE = AsyncAdmissionGate(
    BFF_MAX_CONCURRENCY,
    BFF_MAX_QUEUE,
    BFF_QUEUE_TIMEOUT_SECONDS,
)
BFF_REQUEST_INGRESS_GATE = AsyncAdmissionGate(
    BFF_REQUEST_INGRESS_MAX_CONCURRENCY,
    BFF_REQUEST_INGRESS_MAX_QUEUE,
    BFF_REQUEST_INGRESS_QUEUE_TIMEOUT_SECONDS,
)
BFF_REQUEST_INGRESS_PEER_GATE = KeyedConcurrencyGate(
    BFF_REQUEST_INGRESS_MAX_CONCURRENCY_PER_PEER,
    BFF_REQUEST_INGRESS_MAX_CONCURRENCY + BFF_REQUEST_INGRESS_MAX_QUEUE,
)
APPCODE_ARCHIVE_CACHE = AppcodeArchiveCache(
    APPCODE_CACHE_ENTRIES,
    APPCODE_CACHE_MAX_BYTES,
)
APPCODE_PREBUILT_VERIFICATION_CACHE = _PrebuiltAppcodeVerificationCache(
    APPCODE_CACHE_ENTRIES
)
APPLICATION_GRAPH_CACHE = _ApplicationGraphCache(
    BFF_APPLICATION_GRAPH_CACHE_ENTRIES,
    revalidate=BFF_CACHE_REVALIDATION,
)
APPCODE_BUILD_GATE = threading.BoundedSemaphore(APPCODE_BUILD_MAX_CONCURRENCY)
APPCODE_DOWNLOAD_GATE = AsyncAdmissionGate(
    APPCODE_DOWNLOAD_MAX_CONCURRENCY,
    APPCODE_DOWNLOAD_MAX_QUEUE,
    APPCODE_DOWNLOAD_QUEUE_TIMEOUT_SECONDS,
)
APPCODE_DOWNLOAD_PEER_GATE = KeyedConcurrencyGate(
    APPCODE_DOWNLOAD_MAX_CONCURRENCY_PER_PEER,
    APPCODE_DOWNLOAD_MAX_CONCURRENCY + APPCODE_DOWNLOAD_MAX_QUEUE,
)
PUBLIC_ASSET_AUTHORIZATION_CACHE = _PublicAssetAuthorizationCache(
    PUBLIC_ASSET_AUTHORIZATION_CACHE_ENTRIES
)
PUBLIC_ASSET_GATE = AsyncAdmissionGate(
    PUBLIC_ASSET_MAX_CONCURRENCY,
    PUBLIC_ASSET_MAX_QUEUE,
    PUBLIC_ASSET_QUEUE_TIMEOUT_SECONDS,
)
PUBLIC_ASSET_PEER_GATE = KeyedConcurrencyGate(
    PUBLIC_ASSET_MAX_CONCURRENCY_PER_PEER,
    PUBLIC_ASSET_MAX_CONCURRENCY + PUBLIC_ASSET_MAX_QUEUE,
)
PUBLIC_ASSET_RATE_LIMITER = SlidingWindowRateLimiter(
    PUBLIC_ASSET_RATE_LIMIT_ATTEMPTS,
    PUBLIC_ASSET_RATE_LIMIT_WINDOW_SECONDS,
)
PUBLIC_WIDGET_WHEEL_GATE = AsyncAdmissionGate(
    PUBLIC_WIDGET_WHEEL_MAX_CONCURRENCY,
    PUBLIC_WIDGET_WHEEL_MAX_QUEUE,
    PUBLIC_WIDGET_WHEEL_QUEUE_TIMEOUT_SECONDS,
)
PUBLIC_WIDGET_WHEEL_DIGEST_CACHE = SecureFileDigestCache(
    PUBLIC_WIDGET_WHEEL_DIGEST_CACHE_ENTRIES
)
PUBLIC_WIDGET_WHEEL_RATE_LIMITER = SlidingWindowRateLimiter(
    PUBLIC_WIDGET_WHEEL_RATE_LIMIT_ATTEMPTS,
    PUBLIC_WIDGET_WHEEL_RATE_LIMIT_WINDOW_SECONDS,
)
_BFF_EXECUTOR_OPTIONS = dict(
    max_concurrency=BFF_ISOLATED_MAX_CONCURRENCY,
    max_per_user=BFF_ISOLATED_MAX_PER_USER,
    cpu_seconds=BFF_ISOLATED_CPU_SECONDS,
    memory_bytes=BFF_ISOLATED_MEMORY_BYTES,
    result_max_bytes=BFF_RESULT_MAX_BYTES,
    result_max_depth=BFF_RESULT_MAX_DEPTH,
    result_max_items=BFF_RESULT_MAX_ITEMS,
)
if BFF_EXECUTION_MODE == "sandboxed-process":
    BFF_ISOLATED_EXECUTOR = SandboxedBFFExecutor(
        scratch_path=BFF_SANDBOX_SCRATCH_PATH, policy=BFF_SANDBOX_POLICY,
        scratch_max_bytes=BFF_SANDBOX_SCRATCH_MAX_BYTES,
        scratch_max_files=BFF_SANDBOX_SCRATCH_MAX_FILES,
        import_paths=BFF_SANDBOX_IMPORT_PATHS, **_BFF_EXECUTOR_OPTIONS
    )
elif BFF_EXECUTION_MODE == "isolated-process":
    BFF_ISOLATED_EXECUTOR = ProcessIsolatedBFFExecutor(**_BFF_EXECUTOR_OPTIONS)
else:
    BFF_ISOLATED_EXECUTOR = None
ENABLE_BFF_REPLAY_TOKENS = os.getenv("ENABLE_BFF_REPLAY_TOKENS", "false").lower() == "true"
BFF_REPLAY_TOKEN_BATCH_SIZE = int(os.getenv("BFF_REPLAY_TOKEN_BATCH_SIZE", "12"))
BFF_REPLAY_TOKEN_LOW_WATERMARK = int(os.getenv("BFF_REPLAY_TOKEN_LOW_WATERMARK", "3"))
BFF_REPLAY_TOKEN_TTL_SECONDS = int(os.getenv("BFF_REPLAY_TOKEN_TTL_SECONDS", "300"))
BFF_REPLAY_ISSUE_SESSION_LIMIT = int(
    os.getenv("BFF_REPLAY_ISSUE_SESSION_LIMIT", "30")
)
BFF_REPLAY_ISSUE_PEER_LIMIT = int(os.getenv("BFF_REPLAY_ISSUE_PEER_LIMIT", "120"))
BFF_REPLAY_ISSUE_WORKER_LIMIT = int(
    os.getenv("BFF_REPLAY_ISSUE_WORKER_LIMIT", "1000")
)
BFF_REPLAY_ISSUE_WINDOW_SECONDS = int(
    os.getenv("BFF_REPLAY_ISSUE_WINDOW_SECONDS", "60")
)
BFF_REPLAY_LOCAL_MAX_TOKENS = int(os.getenv("BFF_REPLAY_LOCAL_MAX_TOKENS", "10000"))
BFF_REPLAY_LOCAL_MAX_TOKENS_PER_SESSION = int(
    os.getenv("BFF_REPLAY_LOCAL_MAX_TOKENS_PER_SESSION", "512")
)
BFF_REPLAY_REQUIRE_SHARED_STORE = (
    os.getenv("BFF_REPLAY_REQUIRE_SHARED_STORE", "false").lower() == "true"
)
if not 1 <= BFF_REPLAY_TOKEN_BATCH_SIZE <= 100:
    raise RuntimeError("BFF_REPLAY_TOKEN_BATCH_SIZE must be between 1 and 100")
if not 0 <= BFF_REPLAY_TOKEN_LOW_WATERMARK < BFF_REPLAY_TOKEN_BATCH_SIZE:
    raise RuntimeError(
        "BFF_REPLAY_TOKEN_LOW_WATERMARK must be non-negative and below the batch size"
    )
if not 10 <= BFF_REPLAY_TOKEN_TTL_SECONDS <= AUTH_SESSION_MAX_AGE_SECONDS:
    raise RuntimeError(
        "BFF_REPLAY_TOKEN_TTL_SECONDS must be between 10 seconds and the session maximum age"
    )
if min(
    BFF_REPLAY_ISSUE_SESSION_LIMIT,
    BFF_REPLAY_ISSUE_PEER_LIMIT,
    BFF_REPLAY_ISSUE_WORKER_LIMIT,
    BFF_REPLAY_ISSUE_WINDOW_SECONDS,
    BFF_REPLAY_LOCAL_MAX_TOKENS,
    BFF_REPLAY_LOCAL_MAX_TOKENS_PER_SESSION,
) <= 0:
    raise RuntimeError("BFF replay issuance and storage limits must be greater than zero")
if BFF_REPLAY_TOKEN_BATCH_SIZE > BFF_REPLAY_LOCAL_MAX_TOKENS_PER_SESSION:
    raise RuntimeError("BFF replay batch size cannot exceed the per-session token limit")
if BFF_REPLAY_LOCAL_MAX_TOKENS_PER_SESSION > BFF_REPLAY_LOCAL_MAX_TOKENS:
    raise RuntimeError("BFF replay per-session token limit cannot exceed worker capacity")
if BFF_REPLAY_REQUIRE_SHARED_STORE and not ENABLE_BFF_REPLAY_TOKENS:
    raise RuntimeError(
        "BFF_REPLAY_REQUIRE_SHARED_STORE requires ENABLE_BFF_REPLAY_TOKENS"
    )
if REQUIRE_PREBUILT_APPCODE and not APPCODE_PREBUILT_DIRECTORY:
    raise RuntimeError(
        "PYTINCTURE_REQUIRE_PREBUILT_APPCODE requires "
        "PYTINCTURE_APPCODE_PREBUILT_DIRECTORY"
    )
if REQUIRE_PREBUILT_APPCODE and ENABLE_BFF_REPLAY_TOKENS:
    raise RuntimeError(
        "Required prebuilt appcode is incompatible with session-specific "
        "BFF replay clients"
    )
BFF_REPLAY_SESSION_ISSUE_LIMITER = SlidingWindowRateLimiter(
    BFF_REPLAY_ISSUE_SESSION_LIMIT,
    BFF_REPLAY_ISSUE_WINDOW_SECONDS,
)
BFF_REPLAY_PEER_ISSUE_LIMITER = SlidingWindowRateLimiter(
    BFF_REPLAY_ISSUE_PEER_LIMIT,
    BFF_REPLAY_ISSUE_WINDOW_SECONDS,
)
BFF_REPLAY_WORKER_ISSUE_LIMITER = SlidingWindowRateLimiter(
    BFF_REPLAY_ISSUE_WORKER_LIMIT,
    BFF_REPLAY_ISSUE_WINDOW_SECONDS,
    max_keys=1,
)

config_data = {
    "GOOGLE_CLIENT_ID": os.getenv("GOOGLE_CLIENT_ID", ""),
    "GOOGLE_CLIENT_SECRET": os.getenv("GOOGLE_CLIENT_SECRET", ""),
    "MICROSOFT_CLIENT_ID": os.getenv("MICROSOFT_CLIENT_ID", ""),
    "MICROSOFT_CLIENT_SECRET": os.getenv("MICROSOFT_CLIENT_SECRET", ""),
    "MICROSOFT_TENANT_ID": os.getenv("MICROSOFT_TENANT_ID", ""),
    "SECRET_KEY": SAML_SECRET_KEY,
}
config = Config(environ=config_data)

SAML_EMAIL_ATTRIBUTE = os.getenv("SAML_EMAIL_ATTRIBUTE", "email")
SAML_NAME_ATTRIBUTE = os.getenv("SAML_NAME_ATTRIBUTE", "givenName")
SAML_LOGIN_LABEL = os.getenv("SAML_LOGIN_LABEL", "Login with SAML")
SAML_LOGO_URL = os.getenv("SAML_LOGO_URL", "")
SAML_PROVIDERS = os.getenv("SAML_PROVIDERS", "")
SAML_DEFAULT_REDIRECT = os.getenv("SAML_DEFAULT_REDIRECT", "")
SAML_SP_ENTITY_ID = os.getenv("SAML_SP_ENTITY_ID", "")
SAML_SP_ASSERTION_URL = os.getenv("SAML_SP_ASSERTION_CONSUMER_SERVICE_URL", "")
SAML_SP_X509_CERT = os.getenv("SAML_SP_X509_CERT", "")
SAML_SP_PRIVATE_KEY = os.getenv("SAML_SP_PRIVATE_KEY", "")
SAML_IDP_ENTITY_ID = os.getenv("SAML_IDP_ENTITY_ID", "")
SAML_IDP_SSO_URL = os.getenv("SAML_IDP_SSO_URL", "")
SAML_IDP_SLO_URL = os.getenv("SAML_IDP_SLO_URL", "")
SAML_IDP_X509_CERT = os.getenv("SAML_IDP_X509_CERT", "")
SAML_REQUESTED_AUTHN_CONTEXT = os.getenv(
    "SAML_REQUESTED_AUTHN_CONTEXT", "false"
).lower() == "true"
SAML_ALLOWED_ROLES = [
    role.strip().lower()
    for role in os.getenv("SAML_ALLOWED_ROLES", "").split(",")
    if role.strip()
]
SAML_ROLE_ATTRIBUTE_KEYS = [
    key.strip()
    for key in os.getenv("SAML_ROLE_ATTRIBUTE_KEYS", "").split(",")
    if key.strip()
]
if not SAML_ROLE_ATTRIBUTE_KEYS:
    SAML_ROLE_ATTRIBUTE_KEYS = [
        "roles",
        "role",
        "groups",
        "group",
        "http://schemas.auth0.com/roles",
        "http://schemas.microsoft.com/ws/2008/06/identity/claims/role",
    ]
SAML_RELAY_STATE_TTL_SECONDS = int(
    os.getenv(
        "SAML_RELAY_STATE_TTL_SECONDS",
        os.getenv("SAML_REQUEST_CACHE_TTL", "600"),
    )
)
if SAML_RELAY_STATE_TTL_SECONDS <= 0:
    raise RuntimeError("SAML_RELAY_STATE_TTL_SECONDS must be greater than zero")
SAML_RESPONSE_MAX_BYTES = int(os.getenv("SAML_RESPONSE_MAX_BYTES", str(512 * 1024)))
SAML_ACS_RATE_LIMIT_ATTEMPTS = int(os.getenv("SAML_ACS_RATE_LIMIT_ATTEMPTS", "60"))
SAML_ACS_RATE_LIMIT_WINDOW_SECONDS = int(
    os.getenv("SAML_ACS_RATE_LIMIT_WINDOW_SECONDS", "60")
)
SAML_VALIDATION_MAX_CONCURRENCY = int(
    os.getenv("SAML_VALIDATION_MAX_CONCURRENCY", "2")
)
SAML_VALIDATION_MAX_QUEUE = int(os.getenv("SAML_VALIDATION_MAX_QUEUE", "8"))
SAML_VALIDATION_QUEUE_TIMEOUT_SECONDS = float(
    os.getenv("SAML_VALIDATION_QUEUE_TIMEOUT_SECONDS", "1")
)
SAML_VALIDATION_TIMEOUT_SECONDS = float(
    os.getenv("SAML_VALIDATION_TIMEOUT_SECONDS", "10")
)
SAML_PUBLIC_RATE_LIMIT_ATTEMPTS = int(
    os.getenv("SAML_PUBLIC_RATE_LIMIT_ATTEMPTS", "120")
)
SAML_PUBLIC_RATE_LIMIT_WINDOW_SECONDS = int(
    os.getenv("SAML_PUBLIC_RATE_LIMIT_WINDOW_SECONDS", "60")
)
SAML_PUBLIC_MAX_CONCURRENCY = int(
    os.getenv("SAML_PUBLIC_MAX_CONCURRENCY", "4")
)
SAML_PUBLIC_MAX_QUEUE = int(os.getenv("SAML_PUBLIC_MAX_QUEUE", "16"))
SAML_PUBLIC_QUEUE_TIMEOUT_SECONDS = float(
    os.getenv("SAML_PUBLIC_QUEUE_TIMEOUT_SECONDS", "1")
)
SAML_PUBLIC_TIMEOUT_SECONDS = float(
    os.getenv("SAML_PUBLIC_TIMEOUT_SECONDS", "10")
)
SAML_METADATA_CACHE_ENTRIES = int(
    os.getenv("SAML_METADATA_CACHE_ENTRIES", "32")
)
if SAML_RESPONSE_MAX_BYTES <= 0:
    raise RuntimeError("SAML_RESPONSE_MAX_BYTES must be greater than zero")
if ENABLE_SAML_AUTH and SAML_RESPONSE_MAX_BYTES > MAX_REQUEST_BODY_BYTES:
    raise RuntimeError("SAML_RESPONSE_MAX_BYTES cannot exceed MAX_REQUEST_BODY_BYTES")
if min(SAML_ACS_RATE_LIMIT_ATTEMPTS, SAML_ACS_RATE_LIMIT_WINDOW_SECONDS) <= 0:
    raise RuntimeError("SAML ACS rate-limit values must be greater than zero")
if min(
    SAML_PUBLIC_RATE_LIMIT_ATTEMPTS,
    SAML_PUBLIC_RATE_LIMIT_WINDOW_SECONDS,
) <= 0:
    raise RuntimeError("SAML public rate-limit values must be greater than zero")
if min(
    SAML_VALIDATION_MAX_CONCURRENCY,
    SAML_VALIDATION_QUEUE_TIMEOUT_SECONDS,
    SAML_VALIDATION_TIMEOUT_SECONDS,
) <= 0 or SAML_VALIDATION_MAX_QUEUE < 0:
    raise RuntimeError("SAML validation limits must be valid and positive")
if min(
    SAML_PUBLIC_MAX_CONCURRENCY,
    SAML_PUBLIC_QUEUE_TIMEOUT_SECONDS,
    SAML_PUBLIC_TIMEOUT_SECONDS,
    SAML_METADATA_CACHE_ENTRIES,
) <= 0 or SAML_PUBLIC_MAX_QUEUE < 0:
    raise RuntimeError("SAML public endpoint limits must be valid and positive")
if not all(
    math.isfinite(value)
    for value in (
        SAML_PUBLIC_QUEUE_TIMEOUT_SECONDS,
        SAML_PUBLIC_TIMEOUT_SECONDS,
    )
):
    raise RuntimeError("SAML public endpoint timeouts must be finite")
SAML_ACS_RATE_LIMITER = SlidingWindowRateLimiter(
    SAML_ACS_RATE_LIMIT_ATTEMPTS,
    SAML_ACS_RATE_LIMIT_WINDOW_SECONDS,
)
SAML_VALIDATION_GATE = AsyncAdmissionGate(
    SAML_VALIDATION_MAX_CONCURRENCY,
    SAML_VALIDATION_MAX_QUEUE,
    SAML_VALIDATION_QUEUE_TIMEOUT_SECONDS,
)
SAML_PUBLIC_RATE_LIMITER = SlidingWindowRateLimiter(
    SAML_PUBLIC_RATE_LIMIT_ATTEMPTS,
    SAML_PUBLIC_RATE_LIMIT_WINDOW_SECONDS,
)
SAML_PUBLIC_GATE = AsyncAdmissionGate(
    SAML_PUBLIC_MAX_CONCURRENCY,
    SAML_PUBLIC_MAX_QUEUE,
    SAML_PUBLIC_QUEUE_TIMEOUT_SECONDS,
)
_SAML_METADATA_CACHE: OrderedDict[str, str] = OrderedDict()
_SAML_METADATA_CACHE_LOCK = threading.Lock()


def _split_csv(value: Any) -> List[str]:
    return split_csv(value)


def _provider_value(provider: Optional[Dict[str, Any]], *keys: str, default: Any = "") -> Any:
    return saml_provider_value(provider, *keys, default=default)


def _normalize_saml_provider_id(value: str) -> str:
    return normalize_saml_provider_id(value)


def _normalize_saml_provider(raw_provider: Dict[str, Any], fallback_id: str) -> Dict[str, Any]:
    return normalize_saml_provider(raw_provider, fallback_id)


def _load_saml_providers() -> List[Dict[str, Any]]:
    return SAMLProviderCatalog(
        SAML_PROVIDERS,
        default_label=SAML_LOGIN_LABEL,
        default_logo_url=SAML_LOGO_URL,
    ).providers


def _get_saml_provider(provider_id: Optional[str] = None) -> Dict[str, Any]:
    catalog = SAMLProviderCatalog(
        SAML_PROVIDERS,
        default_label=SAML_LOGIN_LABEL,
        default_logo_url=SAML_LOGO_URL,
    )
    return catalog.get(provider_id)


def _get_saml_login_buttons() -> List[Dict[str, str]]:
    return SAMLProviderCatalog(
        SAML_PROVIDERS,
        default_label=SAML_LOGIN_LABEL,
        default_logo_url=SAML_LOGO_URL,
    ).login_buttons()


def _get_saml_allowed_roles(provider: Optional[Dict[str, Any]] = None) -> List[str]:
    return saml_allowed_roles(provider, SAML_ALLOWED_ROLES)


def _get_saml_role_attribute_keys(provider: Optional[Dict[str, Any]] = None) -> List[str]:
    return saml_role_attribute_keys(provider, SAML_ROLE_ATTRIBUTE_KEYS)


# This transaction is deliberately signed-browser state so callbacks can land
# on any worker without Redis or process memory. Strict simultaneous duplicate
# consumption requires an optional shared atomic deployment control.
_SAML_RELAY_STATE_SALT = "pytincture-saml-relay-state-v2"
_SAML_HANDSHAKE_COOKIE_SALT = "pytincture-saml-handshake-cookie-v1"


def _get_saml_relay_state_serializer() -> URLSafeTimedSerializer:
    return URLSafeTimedSerializer(
        SAML_SECRET_KEY,
        salt=_SAML_RELAY_STATE_SALT,
        signer_kwargs={"digest_method": hashlib.sha256},
    )


def _sign_saml_relay_state(payload: Dict[str, Any]) -> str:
    return _get_saml_relay_state_serializer().dumps(payload)


def _load_saml_relay_state(token: Optional[str]) -> Dict[str, Any]:
    if not token:
        raise HTTPException(status_code=400, detail="SAML RelayState is required")

    try:
        payload = _get_saml_relay_state_serializer().loads(
            token,
            max_age=SAML_RELAY_STATE_TTL_SECONDS,
        )
    except SignatureExpired as exc:
        raise HTTPException(status_code=400, detail="SAML RelayState has expired") from exc
    except BadSignature as exc:
        raise HTTPException(status_code=400, detail="Invalid SAML RelayState") from exc

    if not isinstance(payload, dict) or payload.get("version") != 2:
        raise HTTPException(status_code=400, detail="Invalid SAML RelayState")

    transaction_id = payload.get("transaction_id")
    if not isinstance(transaction_id, str) or not transaction_id:
        raise HTTPException(status_code=400, detail="Invalid SAML RelayState")

    return payload


def _get_saml_handshake_cookie_serializer() -> URLSafeTimedSerializer:
    return URLSafeTimedSerializer(
        SAML_SECRET_KEY,
        salt=_SAML_HANDSHAKE_COOKIE_SALT,
        signer_kwargs={"digest_method": hashlib.sha256},
    )


def _saml_handshake_cookie_name(application: str) -> str:
    return f"{_COOKIE_PREFIX}saml-handshake-{application}"


def _saml_handshake_cookie_path(application: str) -> str:
    if AUTH_SESSION_HTTPS_ONLY:
        # The __Host- prefix requires Path=/ and forbids Domain.
        return "/"
    return f"/{quote(application, safe='')}/auth/saml"


def _set_saml_handshake_cookie(
    response: Response,
    application: str,
    transaction: Dict[str, Any],
) -> None:
    response.set_cookie(
        _saml_handshake_cookie_name(application),
        _get_saml_handshake_cookie_serializer().dumps(transaction),
        max_age=SAML_RELAY_STATE_TTL_SECONDS,
        path=_saml_handshake_cookie_path(application),
        secure=AUTH_SESSION_HTTPS_ONLY,
        httponly=True,
        # Cross-site POST binding requires SameSite=None in HTTPS deployments.
        # Lax keeps explicit HTTP-only local development usable.
        samesite="none" if AUTH_SESSION_HTTPS_ONLY else "lax",
    )


def _load_saml_handshake_cookie(
    request: Request,
    application: str,
    transaction_id: str,
) -> Dict[str, Any]:
    token = request.cookies.get(_saml_handshake_cookie_name(application), "")
    if not token:
        raise HTTPException(status_code=400, detail="Invalid or expired SAML login")
    try:
        transaction = _get_saml_handshake_cookie_serializer().loads(
            token,
            max_age=SAML_RELAY_STATE_TTL_SECONDS,
        )
    except (BadSignature, SignatureExpired) as exc:
        raise HTTPException(
            status_code=400,
            detail="Invalid or expired SAML login",
        ) from exc
    if (
        not isinstance(transaction, dict)
        or transaction.get("version") != 1
        or not hmac.compare_digest(
            str(transaction.get("transaction_id", "")),
            transaction_id,
        )
    ):
        raise HTTPException(status_code=400, detail="Invalid or expired SAML login")
    return transaction


def _delete_saml_handshake_cookie(response: Response, application: str) -> None:
    response.delete_cookie(
        _saml_handshake_cookie_name(application),
        path=_saml_handshake_cookie_path(application),
        secure=AUTH_SESSION_HTTPS_ONLY,
        httponly=True,
        samesite="none" if AUTH_SESSION_HTTPS_ONLY else "lax",
    )


def _saml_replay_proof(
    transaction_id: str,
    response_id: str,
    assertion_id: str,
) -> str:
    message = "\0".join((transaction_id, response_id, assertion_id)).encode("utf-8")
    return hmac.new(
        SAML_SECRET_KEY.encode("utf-8"),
        b"pytincture-saml-replay-v1\0" + message,
        hashlib.sha256,
    ).hexdigest()


def _replace_saml_relay_state(
    saml_auth: OneLogin_Saml2_Auth,
    auth_url: str,
    relay_state: str,
) -> str:
    """Replace the placeholder RelayState and refresh any redirect signature."""
    parsed_url = urlsplit(auth_url)
    parameters = dict(parse_qsl(parsed_url.query, keep_blank_values=True))
    if not parameters.get("SAMLRequest"):
        raise RuntimeError("SAML login URL is missing SAMLRequest")

    parameters["RelayState"] = relay_state
    parameters.pop("Signature", None)
    parameters.pop("SigAlg", None)

    security = saml_auth.get_settings().get_security_data()
    if security.get("authnRequestsSigned", False):
        saml_auth.add_request_signature(
            parameters,
            security["signatureAlgorithm"],
        )

    base_url = urlunsplit((parsed_url.scheme, parsed_url.netloc, parsed_url.path, "", ""))
    return saml_auth.redirect_to(base_url, parameters)


def _normalize_certificate(value: str) -> str:
    """
    Ensure certificate/key values pulled from environment variables are newline-normalized.
    """
    if not value:
        return value
    return value.replace("\\n", "\n").strip()


def _extract_request_origin(request: Request) -> Dict[str, Any]:
    """
    Resolve protocol, host, and port taking reverse proxy headers into account.
    """
    if CANONICAL_ORIGIN:
        canonical = urlsplit(CANONICAL_ORIGIN)
        port = canonical.port or (443 if canonical.scheme == "https" else 80)
        return {
            "protocol": canonical.scheme,
            "host": canonical.hostname,
            "host_with_port": canonical.netloc,
            "port": port,
            "base_url": CANONICAL_ORIGIN,
        }

    protocol = request.url.scheme
    forwarded_host = None
    if TRUST_PROXY_HEADERS:
        protocol = request.headers.get("x-forwarded-proto") or protocol
        forwarded_host = request.headers.get("x-forwarded-host")
    host_header = forwarded_host or request.headers.get("host")
    hostname = request.url.hostname or "localhost"
    host = hostname

    port = request.url.port
    if port is None:
        port = 443 if protocol == "https" else 80

    if host_header:
        if ":" in host_header:
            potential_host, potential_port = host_header.split(":", 1)
            host = potential_host.strip() or hostname
            try:
                port = int(potential_port)
            except ValueError:
                port = port
        else:
            host = host_header.strip() or hostname

    forwarded_port = request.headers.get("x-forwarded-port") if TRUST_PROXY_HEADERS else None
    if forwarded_port:
        try:
            port = int(forwarded_port)
        except ValueError:
            pass

    default_port = 443 if protocol == "https" else 80
    if host_header:
        host_with_port = host_header
    else:
        host_with_port = host if port == default_port else f"{host}:{port}"

    base_url = f"{protocol}://{host_with_port}"
    return {
        "protocol": protocol,
        "host": host,
        "host_with_port": host_with_port,
        "port": port,
        "base_url": base_url,
    }


def _apply_saml_template(value: str, application: str, origin: Dict[str, Any]) -> str:
    """
    Replace supported placeholders in configuration strings.
    """
    if not value:
        return value
    return (
        value
        .replace("{application}", application)
        .replace("{base_url}", origin["base_url"])
        .replace("{host}", origin["host"])
        .replace("{host_with_port}", origin["host_with_port"])
        .replace("{protocol}", origin["protocol"])
    )


def _debug_session_state(stage: str, request: Request) -> None:
    """
    Emit diagnostic information about the Starlette session + cookies.
    """
    try:
        cookie_value = request.cookies.get(_SESSION_COOKIE)
        cookie_present = cookie_value is not None
        cookie_length = len(cookie_value) if cookie_present else 0
        session_keys = list(request.session.keys())
        logger.debug(
            "SAML session stage=%s cookie_present=%s cookie_size=%s keys=%s",
            stage,
            cookie_present,
            cookie_length,
            session_keys,
        )
    except Exception as exc:  # pragma: no cover - diagnostics only
        logger.debug("Unable to inspect SAML session stage=%s", stage, exc_info=exc)


def _build_saml_settings(request: Request, application: str, provider: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """
    Construct the settings dict consumed by python3-saml using runtime request data.
    """
    origin = _extract_request_origin(request)

    sp_entity_id = _provider_value(provider, "sp_entity_id", "spEntityId", default=SAML_SP_ENTITY_ID)
    sp_assertion_url = _provider_value(
        provider,
        "sp_assertion_consumer_service_url",
        "sp_acs_url",
        "acs_url",
        "spAssertionConsumerServiceUrl",
        default=SAML_SP_ASSERTION_URL,
    )
    sp_cert_value = _provider_value(provider, "sp_x509_cert", "sp_cert", "spX509Cert", default=SAML_SP_X509_CERT)
    sp_key_value = _provider_value(provider, "sp_private_key", "spPrivateKey", default=SAML_SP_PRIVATE_KEY)
    idp_entity_value = _provider_value(provider, "idp_entity_id", "idpEntityId", default=SAML_IDP_ENTITY_ID)
    idp_sso_value = _provider_value(provider, "idp_sso_url", "idpSsoUrl", default=SAML_IDP_SSO_URL)
    idp_slo_value = _provider_value(provider, "idp_slo_url", "idpSloUrl", default=SAML_IDP_SLO_URL)
    idp_cert_value = _provider_value(provider, "idp_x509_cert", "idp_cert", "idpX509Cert", default=SAML_IDP_X509_CERT)

    default_entity = f"{origin['base_url']}/{application}/auth/saml/metadata"
    entity_id = _apply_saml_template(sp_entity_id or default_entity, application, origin)

    default_acs = f"{origin['base_url']}/{application}/auth/saml/acs"
    if not sp_assertion_url and entity_id:
        parsed_entity = urlparse(entity_id)
        if parsed_entity.scheme and parsed_entity.netloc:
            default_acs = f"{parsed_entity.scheme}://{parsed_entity.netloc}/{application}/auth/saml/acs"
    acs_url = _apply_saml_template(sp_assertion_url or default_acs, application, origin)

    idp_entity = _apply_saml_template(idp_entity_value, application, origin)
    idp_sso = _apply_saml_template(idp_sso_value, application, origin)
    idp_slo = _apply_saml_template(idp_slo_value, application, origin) if idp_slo_value else ""
    idp_cert = _normalize_certificate(idp_cert_value)

    if not idp_entity or not idp_sso or not idp_cert:
        raise RuntimeError("SAML IdP configuration is incomplete. Ensure each provider has idp_entity_id, idp_sso_url, and idp_x509_cert, or set SAML_IDP_ENTITY_ID, SAML_IDP_SSO_URL, and SAML_IDP_X509_CERT.")

    sp_settings: Dict[str, Any] = {
        "entityId": entity_id,
        "assertionConsumerService": {
            "url": acs_url,
            "binding": "urn:oasis:names:tc:SAML:2.0:bindings:HTTP-POST",
        },
        "NameIDFormat": "urn:oasis:names:tc:SAML:1.1:nameid-format:emailAddress",
    }

    sp_cert = _normalize_certificate(sp_cert_value)
    sp_key = _normalize_certificate(sp_key_value)
    if sp_cert:
        sp_settings["x509cert"] = sp_cert
    if sp_key:
        sp_settings["privateKey"] = sp_key

    idp_settings: Dict[str, Any] = {
        "entityId": idp_entity,
        "singleSignOnService": {
            "url": idp_sso,
            "binding": "urn:oasis:names:tc:SAML:2.0:bindings:HTTP-Redirect",
        },
        "x509cert": idp_cert,
    }

    if idp_slo:
        idp_settings["singleLogoutService"] = {
            "url": idp_slo,
            "binding": "urn:oasis:names:tc:SAML:2.0:bindings:HTTP-Redirect",
        }

    debug_enabled = os.getenv("SAML_DEBUG", "false").lower() == "true"
    return {
        "strict": True,
        "debug": debug_enabled,
        "sp": sp_settings,
        "idp": idp_settings,
        "security": {
            "requestedAuthnContext": SAML_REQUESTED_AUTHN_CONTEXT,
            "rejectDeprecatedAlgorithm": True,
        },
    }


def _build_saml_request_data(request: Request, post_data: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """
    Translate a FastAPI Request into the structure expected by python3-saml.
    """
    origin = _extract_request_origin(request)
    return {
        "https": "on" if origin["protocol"] == "https" else "off",
        "http_host": origin["host_with_port"],
        "server_port": str(origin["port"]),
        "script_name": request.url.path,
        "get_data": dict(request.query_params),
        "post_data": post_data or {},
    }


def _init_saml_auth(request: Request, application: str, provider: Optional[Dict[str, Any]] = None, post_data: Optional[Dict[str, Any]] = None) -> OneLogin_Saml2_Auth:
    """
    Convenience wrapper to instantiate a SAML Auth client.
    """
    request_data = _build_saml_request_data(request, post_data=post_data)
    settings = _build_saml_settings(request, application, provider=provider)
    return OneLogin_Saml2_Auth(request_data, old_settings=settings)


def _build_saml_login_redirect(
    request_data: Dict[str, Any],
    settings: Dict[str, Any],
    transaction_id: str,
) -> tuple[str, str]:
    """Build and sign an IdP redirect entirely inside a bounded worker."""

    saml_auth = OneLogin_Saml2_Auth(request_data, old_settings=settings)
    auth_url = saml_auth.login(return_to="pytincture-relay-state")
    request_id = saml_auth.get_last_request_id()
    if not request_id:
        raise RuntimeError("SAML login did not generate a request ID")
    relay_token = _sign_saml_relay_state(
        {"version": 2, "transaction_id": transaction_id}
    )
    return _replace_saml_relay_state(saml_auth, auth_url, relay_token), request_id


def _saml_metadata_fingerprint(settings: Dict[str, Any]) -> str:
    canonical = json.dumps(
        {"framework_version": __version__, "settings": settings},
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=True,
    ).encode("utf-8")
    return hashlib.sha256(canonical).hexdigest()


def _generate_saml_metadata(settings: Dict[str, Any]) -> str:
    """Generate and validate SP metadata inside a bounded worker."""

    saml_settings = OneLogin_Saml2_Settings(
        settings=settings,
        sp_validation_only=True,
    )
    metadata_xml = saml_settings.get_sp_metadata()
    errors = saml_settings.validate_metadata(metadata_xml)
    if errors:
        allowed_errors = {"sp_acs_url_invalid", "sp_entity_id_invalid"}
        if any(error not in allowed_errors for error in errors):
            raise RuntimeError("SAML metadata validation failed")
    return metadata_xml


def _cached_saml_metadata(fingerprint: str) -> Optional[str]:
    with _SAML_METADATA_CACHE_LOCK:
        metadata_xml = _SAML_METADATA_CACHE.get(fingerprint)
        if metadata_xml is not None:
            _SAML_METADATA_CACHE.move_to_end(fingerprint)
        return metadata_xml


def _cache_saml_metadata(fingerprint: str, metadata_xml: str) -> None:
    with _SAML_METADATA_CACHE_LOCK:
        _SAML_METADATA_CACHE[fingerprint] = metadata_xml
        _SAML_METADATA_CACHE.move_to_end(fingerprint)
        while len(_SAML_METADATA_CACHE) > SAML_METADATA_CACHE_ENTRIES:
            _SAML_METADATA_CACHE.popitem(last=False)


def _get_saml_default_redirect(application: str, request: Request, provider: Optional[Dict[str, Any]] = None) -> str:
    """
    Produce the default redirect target using optional templates.
    """
    origin = _extract_request_origin(request)
    default_target = f"/{application}"
    default_redirect = _provider_value(provider, "default_redirect", "defaultRedirect", default=SAML_DEFAULT_REDIRECT)
    configured_target = _apply_saml_template(default_redirect, application, origin) if default_redirect else ""
    return configured_target or default_target


def _get_saml_attribute(attributes: Dict[str, List[str]], attribute_name: str) -> Optional[str]:
    """
    Helper to fetch the first attribute value, returning None if missing.
    """
    if not attribute_name:
        return None

    values = attributes.get(attribute_name)
    if values is None:
        lowered_lookup = {key.lower(): key for key in attributes.keys()}
        matched_key = lowered_lookup.get(attribute_name.lower())
        if matched_key:
            values = attributes.get(matched_key)

    if not values:
        return None
    if isinstance(values, list):
        return values[0]
    return values


def _sanitize_return_to(value: Optional[str]) -> Optional[str]:
    """
    Ensure return_to targets remain on the same origin by allowing only relative URLs.
    """
    if not value:
        return None

    candidate = value.strip()
    if not candidate:
        return None

    parsed = urlparse(candidate)
    if parsed.scheme or parsed.netloc:
        return None

    path = parsed.path or ""
    if not path.startswith("/") or path.startswith("//"):
        return None

    sanitized = path
    if parsed.query:
        sanitized += f"?{parsed.query}"
    if parsed.fragment:
        sanitized += f"#{parsed.fragment}"
    return sanitized


# Microsoft login consumes only OIDC identity claims. Pytincture neither stores
# nor refreshes provider tokens, so requesting offline_access would add unused
# consent and refresh-token exposure.
_MICROSOFT_OIDC_SCOPES = "openid email profile"


def _oauth_client_kwargs(scope: str) -> dict[str, Any]:
    kwargs: dict[str, Any] = {"scope": scope}
    if OAuthTimeout is not None:
        kwargs["timeout"] = OAuthTimeout(
            connect=OAUTH_CONNECT_TIMEOUT_SECONDS,
            read=OAUTH_READ_TIMEOUT_SECONDS,
            write=OAUTH_WRITE_TIMEOUT_SECONDS,
            pool=OAUTH_POOL_TIMEOUT_SECONDS,
        )
    return kwargs


# Create an OAuth object and register supported providers
if ENABLE_GOOGLE_AUTH or ENABLE_MICROSOFT_AUTH:
    oauth = OAuth(config)
    if ENABLE_GOOGLE_AUTH:
        oauth.register(
            name="google",
            client_id=config.get("GOOGLE_CLIENT_ID"),
            client_secret=config.get("GOOGLE_CLIENT_SECRET"),
            # Use the well-known OIDC discovery document
            server_metadata_url="https://accounts.google.com/.well-known/openid-configuration",
            client_kwargs=_oauth_client_kwargs("openid email profile"),
        )
    if ENABLE_MICROSOFT_AUTH:
        microsoft_tenant_id = config.get("MICROSOFT_TENANT_ID")
        if not valid_microsoft_tenant_id(
            str(microsoft_tenant_id or ""),
            allow_multitenant=_PYTINCTURE_CONFIG.microsoft_allow_multitenant,
        ):
            raise RuntimeError(
                "Microsoft authentication requires an explicit MICROSOFT_TENANT_ID, "
                "or organizations with MICROSOFT_ALLOW_MULTITENANT=true"
            )
        microsoft_tenant_id = str(microsoft_tenant_id).strip()
        microsoft_client_options = {}
        if microsoft_tenant_id.casefold() == "organizations":
            microsoft_tenant_id = "organizations"
            microsoft_client_options["client_cls"] = microsoft_organizations_client_cls()
        oauth.register(
            name="microsoft",
            client_id=config.get("MICROSOFT_CLIENT_ID"),
            client_secret=config.get("MICROSOFT_CLIENT_SECRET"),
            server_metadata_url=f"https://login.microsoftonline.com/{microsoft_tenant_id}/v2.0/.well-known/openid-configuration",
            client_kwargs=_oauth_client_kwargs(_MICROSOFT_OIDC_SCOPES),
            **microsoft_client_options,
        )
else:
    oauth = None

# Add session middleware (needed to store "return_to" and user info)
_SESSION_MIDDLEWARE_OPTIONS = dict(
    secret_key=SAML_SECRET_KEY,
    session_cookie=_SESSION_COOKIE,
    previous_secret_keys=AUTH_SESSION_PREVIOUS_SECRET_KEYS,
    max_age=AUTH_SESSION_MAX_AGE_SECONDS,
    absolute_max_age=AUTH_SESSION_ABSOLUTE_MAX_AGE_SECONDS,
    max_cookie_bytes=AUTH_SESSION_MAX_COOKIE_BYTES,
    same_site=AUTH_SESSION_SAME_SITE,
    https_only=AUTH_SESSION_HTTPS_ONLY,
)
app.add_middleware(RotatingSessionMiddleware, **_SESSION_MIDDLEWARE_OPTIONS)


def with_session(asgi_app):
    """Wrap an ASGI app in this app's own session middleware: same keys, cookie and ages.

    A live microapp host uses it so its proxy reads and slides the platform
    session exactly as the base app does.
    """
    return RotatingSessionMiddleware(asgi_app, **_SESSION_MIDDLEWARE_OPTIONS)
app.add_middleware(RequestBodyLimitMiddleware, max_bytes=MAX_REQUEST_BODY_BYTES)

# ================
# SAML SSO SETUP
# ================


async def _admit_saml_public_request(
    request: Request,
    application: str,
) -> None:
    """Rate-limit public SAML work and prove the application exists first."""

    allowed, retry_after = SAML_PUBLIC_RATE_LIMITER.allow(
        _saml_acs_peer_key(request)
    )
    if not allowed:
        raise HTTPException(
            status_code=429,
            detail="Too many SAML setup requests",
            headers={"Retry-After": str(retry_after)},
        )
    await _require_auth_application(application)


@app.get(
    "/{application}/auth/saml/login",
    operation_id="initiateSamlAuth",
    response_class=RedirectResponse,
    responses={
        302: {"description": "RedirectResponse (to IdP login)"},
        404: {"description": "HTTPException (if SAML disabled)"},
        500: {"description": "HTTPException (if configuration error)"},
    },
)
async def saml_login(request: Request, application: str):
    return await _saml_login(request, application)


@app.get(
    "/{application}/auth/saml/{provider_id}/login",
    operation_id="initiateSamlProviderAuth",
    response_class=RedirectResponse,
    responses={
        302: {"description": "RedirectResponse (to IdP login)"},
        404: {"description": "HTTPException (if SAML disabled or provider missing)"},
        500: {"description": "HTTPException (if configuration error)"},
    },
)
async def saml_provider_login(request: Request, application: str, provider_id: str):
    return await _saml_login(request, application, provider_id=provider_id)


async def _saml_login(request: Request, application: str, provider_id: Optional[str] = None):
    """
    Redirect the user to the configured SAML Identity Provider.
    """
    if not ENABLE_SAML_AUTH:
        raise HTTPException(status_code=404, detail="SAML authentication not enabled")

    await _admit_saml_public_request(request, application)
    provider = _get_saml_provider(provider_id)

    _debug_session_state("saml_login:entry", request)
    return_to = request.query_params.get("return_to")
    safe_return_to = _sanitize_return_to(return_to)
    if safe_return_to:
        request.session["return_to"] = safe_return_to

    transaction_id = secrets.token_urlsafe(32)
    try:
        request_data = _build_saml_request_data(request)
        settings = _build_saml_settings(request, application, provider=provider)
        auth_url, request_id = await _run_bounded_thread_stage(
            SAML_PUBLIC_GATE,
            _build_saml_login_redirect,
            request_data,
            settings,
            transaction_id,
            timeout_seconds=SAML_PUBLIC_TIMEOUT_SECONDS,
            unavailable_detail="SAML setup capacity is temporarily unavailable",
        )
    except HTTPException:
        raise
    except RuntimeError as config_error:
        raise HTTPException(status_code=500, detail="SAML configuration error") from config_error
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=500, detail="SAML initialization failed") from exc

    session_return_to = _sanitize_return_to(request.session.pop("return_to", None))
    fallback_return = safe_return_to or session_return_to

    transaction_record = {
        "version": 1,
        "transaction_id": transaction_id,
        "application": application,
        "provider_id": provider["id"],
        "request_id": request_id,
        "return_to": fallback_return,
    }

    request.session.pop("saml_request_id", None)
    request.session.pop("saml_provider_id", None)
    response = RedirectResponse(url=auth_url)
    _set_saml_handshake_cookie(response, application, transaction_record)
    return response


@app.post(
    "/{application}/auth/saml/acs",
    operation_id="handleSamlAuthCallback",
    response_class=RedirectResponse,
    responses={
        302: {"description": "RedirectResponse (to original path after login)"},
        400: {
            "description": "HTTPException (if SAML response invalid)"},
        401: {"description": "HTTPException (if user not authorized)"},
        429: {"description": "HTTPException (if ACS rate limit is exceeded)"},
        404: {"description": "HTTPException (if SAML disabled)"},
    },
)
async def saml_assertion_consumer(request: Request, application: str):
    return await _saml_assertion_consumer(request, application)


@app.post(
    "/{application}/auth/saml/{provider_id}/acs",
    operation_id="handleSamlProviderAuthCallback",
    response_class=RedirectResponse,
    responses={
        302: {"description": "RedirectResponse (to original path after login)"},
        400: {"description": "HTTPException (if SAML response invalid)"},
        401: {"description": "HTTPException (if user not authorized)"},
        429: {"description": "HTTPException (if ACS rate limit is exceeded)"},
        404: {"description": "HTTPException (if SAML disabled or provider missing)"},
    },
)
async def saml_provider_assertion_consumer(request: Request, application: str, provider_id: str):
    return await _saml_assertion_consumer(request, application, provider_id=provider_id)


def _saml_acs_peer_key(request: Request) -> str:
    peer = request.client.host if request.client else "unknown"
    if TRUST_PROXY_HEADERS:
        forwarded = request.headers.get("x-forwarded-for", "").split(",", 1)[0].strip()
        if forwarded:
            try:
                peer = str(ipaddress.ip_address(forwarded))
            except ValueError:
                pass
    try:
        return str(ipaddress.ip_address(peer))
    except ValueError:
        return str(peer)[:128]


def _validate_saml_assertion(
    request: Request,
    application: str,
    provider: Dict[str, Any],
    post_data: Dict[str, Any],
    request_id: str,
) -> Dict[str, Any]:
    """Run toolkit signature/XML work in a bounded worker thread."""

    try:
        saml_auth = _init_saml_auth(
            request,
            application,
            provider=provider,
            post_data=post_data,
        )
        try:
            saml_auth.process_response(request_id=request_id)
        except OneLogin_Saml2_ValidationError as validation_error:
            logger.warning(
                "SAML response validation failed correlation_id=%s code=%s",
                getattr(request.state, "correlation_id", ""),
                validation_error.code,
            )
            raise
    except RuntimeError as config_error:
        raise HTTPException(
            status_code=500, detail="SAML configuration error"
        ) from config_error
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=400, detail="Invalid SAML response") from exc

    errors = saml_auth.get_errors()
    if errors:
        logger.warning(
            "SAML response rejected correlation_id=%s error_codes=%s",
            getattr(request.state, "correlation_id", ""),
            errors,
        )
        raise HTTPException(status_code=400, detail="Invalid SAML response")
    if not saml_auth.is_authenticated():
        raise HTTPException(status_code=401, detail="SAML authentication failed")

    response_in_response_to = saml_auth.get_last_response_in_response_to()
    response_id = saml_auth.get_last_message_id()
    assertion_id = saml_auth.get_last_assertion_id()
    if (
        response_in_response_to != request_id
        or not isinstance(response_id, str)
        or not response_id
        or not isinstance(assertion_id, str)
        or not assertion_id
    ):
        raise HTTPException(status_code=400, detail="Invalid SAML response correlation")

    response_xml = saml_auth.get_last_response_xml()
    try:
        validate_authenticated_saml_correlation(response_xml, request_id)
    except (RuntimeError, TypeError, ValueError) as exc:
        raise HTTPException(
            status_code=400, detail="Invalid SAML response correlation"
        ) from exc

    expirations: List[float] = []
    for getter_name in (
        "get_session_expiration",
        "get_last_assertion_not_on_or_after",
    ):
        getter = getattr(saml_auth, getter_name, None)
        if callable(getter):
            value = getter()
            if value is not None:
                if not isinstance(value, (int, float)) or not math.isfinite(value):
                    raise HTTPException(
                        status_code=400, detail="Invalid SAML response expiry"
                    )
                expirations.append(float(value))
    try:
        expirations.extend(saml_assertion_expirations(response_xml))
    except (RuntimeError, TypeError, ValueError) as exc:
        raise HTTPException(
            status_code=400, detail="Invalid SAML response expiry"
        ) from exc

    return {
        "response_id": response_id,
        "assertion_id": assertion_id,
        "authentication_expires_at": min(expirations) if expirations else None,
        "attributes": saml_auth.get_attributes(),
        "name_id": saml_auth.get_nameid(),
    }


async def _saml_assertion_consumer(request: Request, application: str, provider_id: Optional[str] = None):
    """
    Handle the assertion consumer service (ACS) endpoint invoked by the IdP.
    """
    if not ENABLE_SAML_AUTH:
        raise HTTPException(status_code=404, detail="SAML authentication not enabled")

    # Reject unknown providers before admitting or reading an anonymous body.
    _get_saml_provider(provider_id)

    allowed, retry_after = SAML_ACS_RATE_LIMITER.allow(_saml_acs_peer_key(request))
    if not allowed:
        raise HTTPException(
            status_code=429,
            detail="Too many SAML authentication attempts",
            headers={"Retry-After": str(retry_after)},
        )

    await _buffer_auth_request_body(
        request,
        application,
        expected_content_types={
            "application/x-www-form-urlencoded",
            "multipart/form-data",
        },
    )
    _debug_session_state("saml_acs:entry", request)
    form_data = await request.form()
    post_data = dict(form_data.multi_items())
    try:
        await _run_bounded_thread_stage(
            SAML_VALIDATION_GATE,
            validate_saml_response_xml,
            post_data.get("SAMLResponse", ""),
            SAML_RESPONSE_MAX_BYTES,
            timeout_seconds=SAML_VALIDATION_TIMEOUT_SECONDS,
            unavailable_detail="SAML validation capacity is temporarily unavailable",
        )
    except HTTPException as exc:
        if exc.status_code == 503:
            raise
        raise HTTPException(status_code=400, detail="Invalid SAML response") from exc
    except (RuntimeError, ValueError) as exc:
        logger.warning(
            "SAML response pre-validation failed correlation_id=%s reason=%s",
            getattr(request.state, "correlation_id", ""),
            type(exc).__name__,
        )
        raise HTTPException(status_code=400, detail="Invalid SAML response") from exc
    relay_token = post_data.get("RelayState")
    relay_state = _load_saml_relay_state(relay_token)
    transaction_id = relay_state["transaction_id"]
    transaction = _load_saml_handshake_cookie(
        request,
        application,
        transaction_id,
    )
    if transaction.get("application") != application:
        raise HTTPException(status_code=400, detail="Invalid or expired SAML login")

    state_provider_id = transaction.get("provider_id")
    if not isinstance(state_provider_id, str) or not state_provider_id:
        raise HTTPException(status_code=400, detail="Invalid or expired SAML login")
    resolved_provider_id = provider_id or state_provider_id
    provider = _get_saml_provider(resolved_provider_id)
    if provider["id"] != state_provider_id:
        raise HTTPException(status_code=400, detail="SAML provider mismatch")

    request_id = transaction.get("request_id")
    if not isinstance(request_id, str) or not request_id:
        raise HTTPException(status_code=400, detail="Invalid or expired SAML login")
    request.session.pop("saml_request_id", None)
    request.session.pop("saml_provider_id", None)
    validated = await _run_bounded_thread_stage(
        SAML_VALIDATION_GATE,
        _validate_saml_assertion,
        request,
        application,
        provider,
        post_data,
        request_id,
        timeout_seconds=SAML_VALIDATION_TIMEOUT_SECONDS,
        unavailable_detail="SAML validation capacity is temporarily unavailable",
    )
    response_id = validated["response_id"]
    assertion_id = validated["assertion_id"]
    authentication_expires_at = validated["authentication_expires_at"]
    if authentication_expires_at is not None and authentication_expires_at <= time.time():
        raise HTTPException(status_code=400, detail="SAML response has expired")

    replay_proof = _saml_replay_proof(transaction_id, response_id, assertion_id)
    previous_replay_proof = str(request.session.get("saml_replay_proof", ""))
    if previous_replay_proof and hmac.compare_digest(
        previous_replay_proof,
        replay_proof,
    ):
        raise HTTPException(status_code=400, detail="Invalid or replayed SAML login")

    consumed_transaction = transaction

    attributes = validated["attributes"]
    name_id = validated["name_id"]
    
    email_candidate_keys = [
        key for key in [
            SAML_EMAIL_ATTRIBUTE,
            "email",
            "mail",
            "emailaddress",
            "http://schemas.xmlsoap.org/ws/2005/05/identity/claims/emailaddress",
            "http://schemas.xmlsoap.org/ws/2005/05/identity/claims/upn",
        ]
        if key
    ]

    email_attr = None
    for candidate_key in email_candidate_keys:
        email_attr = _get_saml_attribute(attributes, candidate_key)
        if email_attr:
            break

    if not email_attr:
        email_attr = name_id

    if not email_attr:
        raise HTTPException(status_code=400, detail="SAML response missing required email attribute")

    name_attr = _get_saml_attribute(attributes, SAML_NAME_ATTRIBUTE) if SAML_NAME_ATTRIBUTE else None

    # Normalize attributes so they are JSON serializable for session storage.
    normalized_attributes: Dict[str, List[str]] = {
        key: list(values) if isinstance(values, (list, tuple)) else [values]
        for key, values in attributes.items()
    }

    allowed_roles = _get_saml_allowed_roles(provider)
    role_attribute_keys = _get_saml_role_attribute_keys(provider)
    role_values: List[str] = []
    normalized_key_map = {key.lower(): key for key in normalized_attributes.keys()}
    for candidate_key in role_attribute_keys:
        matched_key = normalized_key_map.get(candidate_key.lower())
        if matched_key:
            role_values.extend(normalized_attributes.get(matched_key, []))
    session_roles = _normalize_auth_roles(role_values)

    if allowed_roles:
        flattened_roles = set(session_roles)
        has_allowed_role = any(role in flattened_roles for role in allowed_roles)
        if not has_allowed_role:
            raise HTTPException(status_code=401, detail="Not authorized for this application")

    user_info = {
        "email": email_attr,
        "name": name_attr or "",
        "picture": f"/{application}/appcode/profile.png",
        "auth_type": "saml",
        "auth_provider": provider["id"],
        "auth_provider_label": provider.get("label") or provider["id"],
        "issuer": str(
            _provider_value(provider, "idp_entity_id", "idpEntityId", default="")
        ),
        "subject": str(name_id or ""),
        "roles": session_roles,
        "saml": {
            "provider_id": provider["id"],
            "provider_label": provider.get("label") or provider["id"],
            "name_id": name_id,
        },
    }

    if os.getenv("ALLOWED_EMAILS", "") != "":
        allowed_emails = [email.strip().lower() for email in os.getenv("ALLOWED_EMAILS", "").split(",") if email.strip()]
        if email_attr.lower() not in allowed_emails:
            raise HTTPException(status_code=401, detail="Not authorized")

    _set_authenticated_user(
        request,
        user_info,
        application=application,
        authentication_expires_at=authentication_expires_at,
    )
    request.session["saml_replay_proof"] = replay_proof

    cached_redirect = _sanitize_return_to(consumed_transaction.get("return_to"))
    session_redirect = _sanitize_return_to(request.session.pop("return_to", None))
    if not cached_redirect:
        cached_redirect = session_redirect
    redirect_target = cached_redirect or _get_saml_default_redirect(application, request, provider=provider)
    response = RedirectResponse(url=redirect_target, status_code=302)
    _delete_saml_handshake_cookie(response, application)
    return response


@app.get(
    "/{application}/auth/saml/metadata",
    operation_id="getSamlMetadata",
    responses={
        200: {"description": "Response (SAML metadata XML)"},
        404: {"description": "HTTPException (if SAML disabled)"},
        500: {"description": "HTTPException (if metadata generation fails)"},
    },
)
async def saml_metadata(request: Request, application: str):
    return await _saml_metadata(request, application)


@app.get(
    "/{application}/auth/saml/{provider_id}/metadata",
    operation_id="getSamlProviderMetadata",
    responses={
        200: {"description": "Response (SAML metadata XML)"},
        404: {"description": "HTTPException (if SAML disabled or provider missing)"},
        500: {"description": "HTTPException (if metadata generation fails)"},
    },
)
async def saml_provider_metadata(request: Request, application: str, provider_id: str):
    return await _saml_metadata(request, application, provider_id=provider_id)


async def _saml_metadata(request: Request, application: str, provider_id: Optional[str] = None):
    """
    Provide SP metadata for the configured SAML settings.
    """
    if not ENABLE_SAML_AUTH:
        raise HTTPException(status_code=404, detail="SAML authentication not enabled")

    await _admit_saml_public_request(request, application)
    try:
        provider = _get_saml_provider(provider_id)
        settings = _build_saml_settings(request, application, provider=provider)
        fingerprint = _saml_metadata_fingerprint(settings)
        metadata_xml = _cached_saml_metadata(fingerprint)
        if metadata_xml is None:
            metadata_xml = await _run_bounded_thread_stage(
                SAML_PUBLIC_GATE,
                _generate_saml_metadata,
                settings,
                timeout_seconds=SAML_PUBLIC_TIMEOUT_SECONDS,
                unavailable_detail="SAML setup capacity is temporarily unavailable",
            )
            _cache_saml_metadata(fingerprint, metadata_xml)
    except HTTPException:
        raise
    except RuntimeError as config_error:
        raise HTTPException(status_code=500, detail="SAML configuration error") from config_error
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=500, detail="Failed to generate SAML metadata") from exc

    return Response(content=metadata_xml, media_type="application/xml")


async def _admit_oauth_request(
    request: Request,
    application: str,
    provider_name: str,
    *,
    callback: bool,
) -> None:
    try:
        validate_application_name(application)
    except ValueError:
        raise HTTPException(status_code=404, detail="Application not found") from None
    peer = request.client.host if request.client is not None else "unknown"
    limiter = (
        OAUTH_CALLBACK_RATE_LIMITER
        if callback
        else OAUTH_INITIATION_RATE_LIMITER
    )
    allowed, retry_after = limiter.allow(f"{peer}:{application}:{provider_name}")
    if not allowed:
        raise HTTPException(
            status_code=429,
            detail="OAuth request rate exceeded",
            headers={"Retry-After": str(retry_after)},
        )
    try:
        await run_in_threadpool(
            stat_contained_file,
            get_modules_path(),
            f"{application}.py",
            max_bytes=APPCODE_MAX_FILE_BYTES,
        )
    except (OSError, UnsafePath):
        raise HTTPException(status_code=404, detail="Application not found") from None


async def _oauth_access_token(provider, request: Request, provider_name: str):
    try:
        await OAUTH_EXCHANGE_GATE.acquire()
    except AdmissionRejected as exc:
        raise HTTPException(
            status_code=503,
            detail="Authentication provider capacity is temporarily exhausted",
            headers={"Retry-After": "1"},
        ) from exc
    try:
        try:
            return await asyncio.wait_for(
                provider.authorize_access_token(request),
                timeout=OAUTH_EXCHANGE_TIMEOUT_SECONDS,
            )
        except (asyncio.TimeoutError, OAuthTransportError) as exc:
            logger.warning(
                "%s OAuth provider exchange timed out or was unavailable",
                provider_name,
            )
            raise HTTPException(
                status_code=503,
                detail="Authentication provider is temporarily unavailable",
                headers={"Retry-After": "1"},
            ) from exc
    finally:
        OAUTH_EXCHANGE_GATE.release()

@app.get("/{application}/auth/google", operation_id="initiateGoogleAuth", response_class=RedirectResponse, responses={302: {"description": "RedirectResponse (to Google OAuth URL)"}})
async def auth_google(request: Request, application: str):
    """
    Redirect the user to Google's OAuth2 screen.
    """

    if oauth is None or not ENABLE_GOOGLE_AUTH:
        raise HTTPException(status_code=404, detail="Google authentication not enabled")
    await _admit_oauth_request(
        request,
        application,
        "google",
        callback=False,
    )
    redirect_uri = f"{_request_origin(request)}/{application}/auth/google/callback"

    return await oauth.google.authorize_redirect(request, redirect_uri)

@app.get("/{application}/auth/google/callback", name="auth_google_callback", operation_id="handleGoogleAuthCallback", response_class=RedirectResponse, responses={302: {"description": "RedirectResponse (to original path after login)"}, 401: {"description": "JSONResponse (if OAuth error or not authorized)"}})
async def auth_google_callback(request: Request, application: str):
    """
    Google redirects here after login. Authlib will exchange code for token.
    We'll store user info in the session, then redirect back to original app path.
    """
    if oauth is None or not ENABLE_GOOGLE_AUTH:
        raise HTTPException(status_code=404, detail="Google authentication not enabled")
    await _admit_oauth_request(
        request,
        application,
        "google",
        callback=True,
    )
    try:
        token = await _oauth_access_token(oauth.google, request, "Google")
    except OAuthError as e:
        logger.info("Google OAuth callback rejected", exc_info=e)
        return JSONResponse({"error": "Authentication failed"}, status_code=401)
    
    user_info = token.get("userinfo") or {}
    if not user_info:
        try:
            user_info = await oauth.google.parse_id_token(request, token)
        except Exception:
            user_info = user_info or {}
    if user_info.get("email_verified") is not True:
        return JSONResponse({"error": "Email is not verified"}, status_code=401)
    if str(user_info.get("iss") or "") not in {
        "https://accounts.google.com",
        "accounts.google.com",
    } or not str(user_info.get("sub") or ""):
        return JSONResponse({"error": "Invalid identity claims"}, status_code=401)

    # You can optionally grab user info from token["userinfo"]
    if os.getenv("ALLOWED_EMAILS", "") != "":
        allowed_emails = os.getenv("ALLOWED_EMAILS").split(",")  # Assuming comma-separated
        if user_info.get("email", "").lower() not in [email.strip().lower() for email in allowed_emails]:
            return JSONResponse({"error": "Not authorized"}, status_code=401)

    _set_authenticated_user(
        request,
        user_info,
        application=application,
        auth_type="google",
        auth_provider="google",
        auth_provider_label="Google",
    )

    # See if we stored a "return_to" path earlier; default to "/"
    return_to = _sanitize_return_to(request.session.pop("return_to", None)) or "/"
    return RedirectResponse(url=return_to)

@app.get("/{application}/auth/microsoft", operation_id="initiateMicrosoftAuth", response_class=RedirectResponse, responses={302: {"description": "RedirectResponse (to Microsoft OAuth URL)"}})
async def auth_microsoft(request: Request, application: str):
    """
    Redirect the user to Microsoft's OAuth2 screen.
    """
    if oauth is None or not ENABLE_MICROSOFT_AUTH:
        raise HTTPException(status_code=404, detail="Microsoft authentication not enabled")
    await _admit_oauth_request(
        request,
        application,
        "microsoft",
        callback=False,
    )

    redirect_uri = f"{_request_origin(request)}/{application}/auth/microsoft/callback"

    return await oauth.microsoft.authorize_redirect(request, redirect_uri)

@app.get("/{application}/auth/microsoft/callback", name="auth_microsoft_callback", operation_id="handleMicrosoftAuthCallback", response_class=RedirectResponse, responses={302: {"description": "RedirectResponse (to original path after login)"}, 401: {"description": "JSONResponse (if OAuth error or not authorized)"}})
async def auth_microsoft_callback(request: Request, application: str):
    """
    Microsoft redirects here after login. Authlib will exchange code for token.
    We'll store user info in the session, then redirect back to original app path.
    """
    if oauth is None or not ENABLE_MICROSOFT_AUTH:
        raise HTTPException(status_code=404, detail="Microsoft authentication not enabled")
    await _admit_oauth_request(
        request,
        application,
        "microsoft",
        callback=True,
    )

    try:
        token = await _oauth_access_token(oauth.microsoft, request, "Microsoft")
    except OAuthError as e:
        logger.info("Microsoft OAuth callback rejected", exc_info=e)
        return JSONResponse({"error": "Authentication failed"}, status_code=401)

    user_info = token.get("userinfo") or {}
    if not user_info:
        try:
            user_info = await oauth.microsoft.parse_id_token(request, token)
        except Exception:
            user_info = user_info or {}

    microsoft_tenant_id = os.getenv("MICROSOFT_TENANT_ID", "").strip()
    expected_issuer = f"https://login.microsoftonline.com/{microsoft_tenant_id}/v2.0"
    multitenant = (
        _PYTINCTURE_CONFIG.microsoft_allow_multitenant
        and microsoft_tenant_id.casefold() == "organizations"
    )
    if multitenant:
        valid_identity = valid_microsoft_organization_identity(user_info)
    else:
        valid_identity = (
            bool(microsoft_tenant_id)
            and str(user_info.get("tid") or "") == microsoft_tenant_id
            and str(user_info.get("iss") or "").rstrip("/") == expected_issuer
            and bool(str(user_info.get("sub") or user_info.get("oid") or ""))
        )
    if not valid_identity:
        return JSONResponse({"error": "Invalid tenant or identity claims"}, status_code=401)
    if not user_info.get("sub") and user_info.get("oid"):
        user_info = {**user_info, "sub": user_info["oid"]}

    if os.getenv("ALLOWED_EMAILS", "") != "":
        allowed_emails = os.getenv("ALLOWED_EMAILS").split(",")  # Assuming comma-separated
        if user_info.get("email", "").lower() not in [email.strip().lower() for email in allowed_emails]:
            return JSONResponse({"error": "Not authorized"}, status_code=401)

    _set_authenticated_user(
        request,
        user_info,
        application=application,
        auth_type="microsoft",
        auth_provider="microsoft",
        auth_provider_label="Microsoft",
    )

    return_to = _sanitize_return_to(request.session.pop("return_to", None)) or "/"
    return RedirectResponse(url=return_to)

@app.post("/{application}/auth/logout", operation_id="logoutUser", response_class=RedirectResponse, responses={302: {"description": "RedirectResponse (to login page)"}})
async def logout(request: Request,  application: str):
    """
    Logs the user out of *your app only*.
    """
    user = await require_authenticated_user(request)
    _validate_csrf(request, user)
    revoke_session(str(request.session.get("session_id") or ""))
    _clear_auth_session(request)
    # 2) If stored tokens in session, remove them
    # request.session.pop("token", None)

    # 3) Redirect anywhere in *your* app after local logout
    response = RedirectResponse(url=f"/{application}/login", status_code=302)
    response.delete_cookie(
        _CSRF_COOKIE,
        path="/",
        secure=AUTH_SESSION_HTTPS_ONLY,
        httponly=False,
        samesite=AUTH_SESSION_SAME_SITE,
    )
    return response

# ======================
# LOGIN PAGE
# ======================

@app.get("/{application}/login", response_class=HTMLResponse, operation_id="getLoginPage", responses={200: {"description": "HTMLResponse (login page content)"}})
async def login(request: Request, application: str):
    """
    Serves the login page with options to login via Google and/or Email/Password based on configuration.
    """
    def _resolve_auth_flag(env_name: str, default: bool) -> bool:
        env_value = os.environ.get(env_name)
        if env_value is not None:
            return env_value.lower() == "true"
        return default

    enable_google_auth = _resolve_auth_flag("ENABLE_GOOGLE_AUTH", ENABLE_GOOGLE_AUTH)
    enable_user_login = _resolve_auth_flag("ENABLE_USER_LOGIN", ENABLE_USER_LOGIN)
    enable_saml_auth = _resolve_auth_flag("ENABLE_SAML_AUTH", ENABLE_SAML_AUTH)
    enable_microsoft_auth = _resolve_auth_flag("ENABLE_MICROSOFT_AUTH", ENABLE_MICROSOFT_AUTH)
    login_help_text = os.getenv("LOGIN_HELP_TEXT", "").strip()
    login_csrf_token = _issue_login_csrf_transaction(request, application)

    saml_login_buttons = _get_saml_login_buttons() if enable_saml_auth else []
    if enable_saml_auth and not enable_google_auth and not enable_user_login and not enable_microsoft_auth and len(saml_login_buttons) == 1:
        return RedirectResponse(url=f"/{application}/{saml_login_buttons[0]['href']}", status_code=302)

    # Start building the HTML content
    html_content = """
    <!DOCTYPE html>
    <html>
    <head>
        <title>Login</title>
        <style>
            body { 
                display: flex; 
                justify-content: center; 
                align-items: center; 
                height: 100vh; 
                background-color: #f0f2f5; 
                font-family: Arial, sans-serif;
            }
            .login-container {
                background: white;
                padding: 40px;
                border-radius: 8px;
                box-shadow: 0 2px 8px rgba(0, 0, 0, 0.1);
                text-align: center;
                width: 25vw;
            }
            .login-button {
                background-color: #4285F4;
                color: white;
                padding: 10px 20px;
                border: none;
                border-radius: 4px;
                font-size: 16px;
                cursor: pointer;
                text-decoration: none;
                display: inline-flex;
                align-items: center;
                justify-content: center;
                gap: 10px;
                margin: 10px 0;
                width: 80%;
                box-sizing: border-box;
            }
            .login-button img {
                width: 20px;
                height: 20px;
                object-fit: contain;
                flex: 0 0 auto;
            }
            .submit-button {
                background-color: #4285F4;
                color: white;
                padding: 10px 20px;
                border: none;
                border-radius: 4px;
                font-size: 16px;
                cursor: pointer;
                text-decoration: none;
                display: inline-block;
                margin: 10px 0;
                width: 80%;
            }
            .login-button:hover, .submit-button:hover {
                background-color: #357ae8;
            }
            .input-field {
                width: 100%;
                padding: 10px;
                margin: 10px 0;
                border: 1px solid #ccc;
                border-radius: 4px;
                box-sizing: border-box;
            }
            .divider {
                margin: 20px 0;
                border-bottom: 1px solid #ccc;
                position: relative;
            }
            .divider span {
                background: white;
                padding: 0 10px;
                position: absolute;
                top: -10px;
                left: 50%;
                transform: translateX(-50%);
                color: #777;
            }
            .login-help-text {
                margin: 12px 0;
                padding: 10px 12px;
                border-radius: 4px;
                background: #eef4ff;
                color: #294a7a;
                font-size: 14px;
                line-height: 1.4;
                white-space: pre-line;
            }
        </style>
    </head>
    <body>
        <div class="login-container">
            <h2>Welcome</h2>
            <p>Please log in to continue</p>
    """

    if login_help_text:
        html_content += (
            f'<p class="login-help-text">{escape(login_help_text)}</p>'
        )

    social_buttons = []

    if enable_google_auth:
        social_buttons.append(
            '<a href="auth/google" class="login-button">Login with Google</a>'
        )

    if enable_microsoft_auth:
        social_buttons.append(
            '<a href="auth/microsoft" class="login-button">Login with Microsoft</a>'
        )

    if enable_saml_auth:
        for button in saml_login_buttons:
            label = escape(button["label"])
            logo_url = button.get("logo_url") or ""
            logo_html = ""
            if logo_url:
                safe_logo_url = escape(logo_url)
                logo_html = f'<img src="{safe_logo_url}" alt="" aria-hidden="true">'
            social_buttons.append(
                f'<a href="{escape(button["href"])}" class="login-button">{logo_html}<span>{label}</span></a>'
            )

    if social_buttons:
        html_content += "\n".join(social_buttons)

    # Conditionally add Email/Password login form
    if enable_user_login:
        if social_buttons:
            # Add a divider if both login methods are available
            html_content += '''
                <div class="divider"><span>OR</span></div>
            '''
        html_content += f'''
            <form method="post" action="auth/user">
                <input type="hidden" name="login_csrf_token" value="{login_csrf_token}">
                <input type="email" name="email" class="input-field" placeholder="Email" required>
                <input type="password" name="password" class="input-field" placeholder="Password" required>
                <input type="submit" class="submit-button" value="Login with Email"></input>
            </form>
        '''

    # Handle case where no login methods are enabled
    if not (enable_google_auth or enable_user_login or enable_saml_auth or enable_microsoft_auth):
        html_content += '''
            <p>No login methods are currently available. Please contact support.</p>
        '''

    # Close the HTML tags
    html_content += """
        </div>
    </body>
    </html>
    """

    return HTMLResponse(content=html_content, status_code=200)

@app.post("/{application}/auth/user", operation_id="handleUserAuth", response_class=RedirectResponse, responses={303: {"description": "RedirectResponse (to original path after login)"}, 401: {"description": "JSONResponse (if not authorized)"}})
async def auth_user_callback(request: Request, application: str):
    """
    User logs in via Email/Password.
    """

    if not ENABLE_USER_LOGIN:
        raise HTTPException(status_code=403, detail="User login not enabled")
    await _buffer_auth_request_body(
        request,
        application,
        expected_content_types={
            "application/x-www-form-urlencoded",
            "multipart/form-data",
        },
    )
    form = await request.form()
    _validate_preauthentication_request(
        request, str(form.get("login_csrf_token") or ""), application
    )
    email = str(form.get('email') or "")
    password = str(form.get('password') or "")
    authenticated_claims = await _authenticate_local_user(request, email, password)

    user_info = {
        **authenticated_claims,
        "picture": f"/{application}/appcode/profile.png",
        "auth_type": "user",
        "roles": authenticated_claims.get("roles", authenticated_claims.get("role", [])),
    }

    _set_authenticated_user(
        request,
        user_info,
        application=application,
        auth_type="user",
        auth_provider="user",
        auth_provider_label="Email",
    )

    # See if we stored a "return_to" path earlier; default to "/{application}"
    return_to = _sanitize_return_to(request.session.pop("return_to", None)) or f"/{application}/"
    return RedirectResponse(url=return_to, status_code=303)

# Pydantic model for MCP auth input
class MCPAuthInput(BaseModel):
    email: str
    password: str
    login_csrf_token: str = ""


@app.get(
    "/{application}/auth/mcp",
    operation_id="initiateMcpAuth",
    responses={200: {"description": "One-time login CSRF transaction"}},
)
async def initiate_mcp_auth(request: Request, application: str):
    """Issue the one-time browser-session transaction required for MCP login."""
    if not ENABLE_USER_LOGIN:
        raise HTTPException(status_code=403, detail="User login not enabled")
    return {
        "login_csrf_token": _issue_login_csrf_transaction(request, application),
        "expires_in": AUTH_LOGIN_CSRF_TTL_SECONDS,
    }

@app.post("/{application}/auth/mcp", operation_id="mcpAuth", responses={200: {"description": "JSONResponse with status and session cookie"}, 401: {"description": "HTTPException if not authorized"}, 403: {"description": "HTTPException if user login not enabled"}})
async def mcp_auth(request: Request, application: str):
    """
    MCP-specific authentication endpoint. Authenticates with email and password via JSON, sets session, and returns status. The response includes Set-Cookie header for session, which can be used in subsequent calls.
    """
    if not ENABLE_USER_LOGIN:
        raise HTTPException(status_code=403, detail="User login not enabled")
    await _buffer_auth_request_body(
        request,
        application,
        expected_content_types={"application/json"},
    )
    try:
        payload = await request.json()
        if not isinstance(payload, dict):
            raise ValueError("request must be an object")
        auth_input = MCPAuthInput.model_validate(payload)
    except (json.JSONDecodeError, UnicodeDecodeError, ValidationError, ValueError) as exc:
        raise HTTPException(status_code=422, detail="Invalid authentication request") from exc
    _validate_preauthentication_request(
        request, auth_input.login_csrf_token, application
    )
    authenticated_claims = await _authenticate_local_user(
        request, auth_input.email, auth_input.password
    )
    user_info = {
        **authenticated_claims,
        "picture": f"/{application}/appcode/profile.png",
        "auth_type": "user",
        "roles": authenticated_claims.get("roles", authenticated_claims.get("role", [])),
    }

    session_user = _set_authenticated_user(
        request,
        user_info,
        application=application,
        auth_type="user",
        auth_provider="user",
        auth_provider_label="Email",
    )

    return {**session_user, "status": "authenticated"}

# ======================
# Application API credentials
# ======================
@app.get("/{application}/auth/bff-token", include_in_schema=False)
async def bff_api_auth_status(request: Request, application: str):
    await _api_documentation_modules(application)
    user = await _resolve_auth(request)
    authenticated = isinstance(user, dict) and user.get("is_authenticated") is True
    if authenticated:
        _assert_application_audience(user, application)
    return {
        "authenticated": authenticated,
        "email": user.get("email", "") if authenticated else "",
        "password_login": ENABLE_USER_LOGIN,
        "tokens_enabled": ENABLE_BFF_API_TOKENS,
        "public_token_required": REQUIRE_PUBLIC_BFF_TOKEN,
    }


@app.post("/{application}/auth/client-token", include_in_schema=False)
async def issue_bff_client_token(request: Request, application: str):
    """Exchange an operator-registered application's credentials for a BFF token."""
    if not ENABLE_BFF_API_TOKENS or not BFF_API_CLIENT_REGISTRY:
        raise HTTPException(status_code=404, detail="Not found")
    _validate_api_client_transport(request)
    _validate_bff_browser_request(request)
    peer = request.client.host if request.client else "unknown"
    allowed, retry_after = AUTH_LOGIN_RATE_LIMITER.allow(f"api-client-peer:{peer}")
    if not allowed:
        raise HTTPException(status_code=429, detail="Too many token requests",
            headers={"Retry-After": str(retry_after)})
    await _buffer_auth_request_body(request, application, expected_content_types={"application/json"})
    try:
        body = await request.json()
        if (not isinstance(body, dict) or set(body) != {"grant_type", "client_id", "client_secret"}
                or body["grant_type"] != "client_credentials"
                or not isinstance(body["client_id"], str) or not 1 <= len(body["client_id"]) <= 128
                or not isinstance(body["client_secret"], str) or not 1 <= len(body["client_secret"]) <= 1024):
            raise ValueError()
    except (ValueError, UnicodeDecodeError):
        raise HTTPException(status_code=422, detail="Expected grant_type=client_credentials, client_id and client_secret") from None
    client = await _api_client_store(api_clients.authenticate_client,
        application, body["client_id"], body["client_secret"])
    structured_log(logger, logging.INFO, "bff.client.token",
        correlation_id=getattr(request.state, "correlation_id", ""),
        application=application, client_id=client["client_id"] if client else None,
        authenticated=client is not None)
    if client is None:
        raise HTTPException(status_code=401, detail="Invalid client credentials")
    token = _bff_api_token_serializer().dumps({
        "version": 1, "kind": "api_client", "application": application,
        "client_id": client["client_id"], "revision": client["revision"],
    })
    return {"access_token": token, "token_type": "Bearer", "expires_in": BFF_API_TOKEN_TTL_SECONDS,
            "application": application, "client_id": client["client_id"], "grants": client["grants"]}


@app.post("/{application}/auth/bff-token", include_in_schema=False)
async def issue_bff_api_token(request: Request, application: str):
    if not ENABLE_BFF_API_TOKENS:
        raise HTTPException(status_code=404, detail="Not found")
    await _buffer_auth_request_body(request, application, expected_content_types={"application/json"})
    _validate_bff_browser_request(request)
    user = await _resolve_auth(request)
    if not isinstance(user, dict) or user.get("is_authenticated") is not True:
        raise HTTPException(status_code=401, detail="Sign in before generating an API token")
    _assert_application_audience(user, application)
    _validate_csrf(request, user)
    await _api_documentation_modules(application)
    try:
        body = await request.json()
    except (ValueError, UnicodeDecodeError):
        raise HTTPException(status_code=422, detail="Expected a JSON object with scope") from None
    if not isinstance(body, dict) or set(body) != {"scope"} or body["scope"] not in ("external", "public", "session"):
        raise HTTPException(status_code=422, detail="scope must be external or session (public is a legacy alias)")
    session = {key: request.session[key] for key in (
        "user", "session_id", "auth_issued_at", "auth_expires_at",
    ) if key in request.session}
    expires_at = min(
        time.time() + BFF_API_TOKEN_TTL_SECONDS,
        session.get("auth_issued_at", 0) + AUTH_SESSION_ABSOLUTE_MAX_AGE_SECONDS,
        session.get("auth_expires_at", float("inf")),
    )
    token = _bff_api_token_serializer().dumps({
        "version": 1, "application": application, "scope": body["scope"], "session": session,
    })
    return {
        "access_token": token, "token_type": "Bearer", "scope": body["scope"],
        "application": application, "expires_in": max(0, int(expires_at - time.time())),
    }


# ======================
# The /{application} route
# ======================
def _browser_runtime_settings(application, request, entrypoint):
    source = decode_python_source(entrypoint.content)
    runtime = _find_app_string_setting(
        entrypoint.path, ("APP_BROWSER_RUNTIME",), ("browser_runtime",), source_code=source,
    ) or os.getenv("PYTINCTURE_BROWSER_RUNTIME", "pyodide")
    selected = request.query_params.get("runtime")
    if selected is not None:
        if os.getenv("PYTINCTURE_ALLOW_RUNTIME_SELECTION", "false").lower() not in {"true", "1", "yes", "on"}:
            raise HTTPException(status_code=400, detail="Browser runtime selection is disabled")
        runtime = selected
    if runtime not in {"pyodide", "micropython"}:
        raise HTTPException(status_code=422, detail="Unknown browser runtime")
    delivery = _find_app_string_setting(
        entrypoint.path, ("APP_DELIVERY_MODE",), ("delivery_mode",), source_code=source,
    ) or os.getenv("PYTINCTURE_DELIVERY_MODE", "legacy-package")
    if delivery not in {"legacy-package", "portable-bundle"}:
        raise HTTPException(status_code=422, detail="Unknown application delivery mode")
    if delivery == "legacy-package":
        if runtime != "pyodide":
            raise HTTPException(status_code=422, detail="MicroPython requires delivery_mode=portable-bundle")
        return runtime, delivery, None
    manifest_path = _find_app_string_setting(
        entrypoint.path, ("APP_RUNTIME_MANIFEST",), ("runtime_manifest",), source_code=source,
    )
    if not manifest_path:
        manifest_path = f"browser/{application}/manifest.json"
        try:
            read_contained_file(get_modules_path(), manifest_path, max_bytes=1048576)
        except (OSError, UnsafePath) as exc:
            raise HTTPException(
                status_code=422,
                detail=f"Build {manifest_path} for {runtime}, or declare APP_RUNTIME_MANIFEST",
            ) from exc
    try:
        normalized = normalize_relative_path(manifest_path)
        _resolve_public_asset(application, normalized, get_modules_path())
        manifest_file = read_contained_file(get_modules_path(), normalized, max_bytes=1048576)
        manifest = json.loads(manifest_file.content)
    except (OSError, UnsafePath, ValueError, HTTPException) as exc:
        raise HTTPException(status_code=422, detail="Runtime manifest must be a valid, explicitly public JSON asset") from exc
    supported = manifest.get("runtimes") if isinstance(manifest, dict) else None
    if (not isinstance(manifest, dict) or manifest.get("schema") != 2
            or not isinstance(supported, list) or not supported
            or any(not isinstance(name, str) or name not in {"pyodide", "micropython"} for name in supported)
            or len(set(supported)) != len(supported)):
        raise HTTPException(status_code=422, detail="Invalid browser runtime manifest")
    if runtime not in supported:
        raise HTTPException(status_code=422, detail=f"Application does not support {runtime}")
    if ENABLE_BFF_REPLAY_TOKENS:
        raise HTTPException(status_code=422, detail="Portable browser runtimes do not yet support BFF replay tokens")
    return runtime, delivery, f"/{application}/appcode/{quote(normalized, safe='/._-')}"


@app.get("/{application}/", response_class=HTMLResponse, include_in_schema=False)
@app.get("/{application}", response_class=HTMLResponse, operation_id="getMainApp", responses={200: {"description": "HTMLResponse (modified index.html with widgetset)"}, 302: {"description": "RedirectResponse (to login if not authenticated)"}, 307: {"description": "Redirect to the application page with a trailing slash"}})
async def main_app_route(response: Response, application: str, request: Request):
    """
    1) Check if user is in session.
    2) If not, store this path in session, redirect to /login.
    3) If yes, serve the index.html with the relevant widgetset replaced.
    """
    try:
        validate_application_name(application)
    except ValueError:
        raise HTTPException(status_code=404, detail="Application not found")

    return_path = f"/{application}/"
    if "runtime" in request.query_params:
        return_path += "?runtime=" + quote(request.query_params["runtime"], safe="")

    # Check session
    try:
        user_session = await _resolve_auth(request)
    except HTTPException as auth_error:
        if auth_error.status_code != 401:
            raise
        _clear_auth_session(request)
        request.session["return_to"] = return_path
        return RedirectResponse(url=f"/{application}/login")

    if (
        ENABLE_USER_LOGIN
        or ENABLE_GOOGLE_AUTH
        or ENABLE_MICROSOFT_AUTH
        or ENABLE_SAML_AUTH
    ) and not user_session:
        # Not logged in, so remember where they wanted to go:
        request.session["return_to"] = return_path
        # Then send them to Login page:
        return RedirectResponse(url=f"/{application}/login")

    try:
        _assert_application_audience(user_session, application)
    except HTTPException:
        request.session["return_to"] = return_path
        return RedirectResponse(url=f"/{application}/login")

    # Already logged in, proceed normally
    appcode_folder = get_modules_path()
    try:
        secure_entrypoint = read_contained_file(
            appcode_folder, f"{application}.py"
        )
    except UnsafePath:
        raise HTTPException(status_code=404, detail="Application not found")
    browser_runtime, delivery_mode, runtime_manifest_url = _browser_runtime_settings(application, request, secure_entrypoint)
    # Keep the application document inside its /application/ worker scope.
    # Existing entry URLs remain valid; API and asset routes do not change.
    if not request.url.path.endswith("/"):
        canonical_path = request.url.path + "/"
        if request.url.query:
            canonical_path += "?" + request.url.query
        return RedirectResponse(
            url=canonical_path, status_code=307,
            headers={"Cache-Control": "no-store, max-age=0"},
        )
    widgetset = get_widgetset(application, appcode_folder)
    try:
        widget_asset_manifest = None if runtime_manifest_url else _trusted_widget_manifest(widgetset)
    except WidgetTrustPolicyError as exc:
        logger.error(
            "Application widgetset rejected by deployment trust policy",
            extra={"application": application},
        )
        raise HTTPException(
            status_code=500,
            detail="Application widgetset is not trusted by deployment policy",
        ) from exc
    safe_application = escape(application)
    request_uuid = FRONTEND_INSTANCE_UUID
    backend_widget_sources = _available_backend_widget_sources(
        application,
        widgetset,
        appcode_folder,
    )

    # Modify the index.html to include the application name and widgetset
    index_html = open(f"{STATIC_PATH}/index.html").read()
    preload = "" if runtime_manifest_url else (
        f'<script src="/{safe_application}/frontend/pyodide/0.29.3/full/pyodide.js?uuid={request_uuid}"></script>\n'
        f'<script src="/{safe_application}/frontend/pyodide/0.29.3/full/pyodide.asm.js?uuid={request_uuid}"></script>'
    )
    index_html = index_html.replace("***RUNTIME_PRELOAD***", preload)
    index_html = index_html.replace("***DELIVERY_MODE_JSON***", _html_script_json(delivery_mode))
    index_html = index_html.replace("***BROWSER_RUNTIME_JSON***", _html_script_json(browser_runtime))
    index_html = index_html.replace("***RUNTIME_MANIFEST_JSON***", _html_script_json(runtime_manifest_url))
    environment_catalog = getattr(request.app.state, 'pytincture_environment_catalog_url', None)
    if environment_catalog:
        if browser_runtime != 'pyodide':
            raise HTTPException(status_code=422, detail='Environment bundles require Pyodide')
        environment_catalog = request.scope.get('root_path', '') + environment_catalog
    index_html = index_html.replace('***ENVIRONMENT_CATALOG_JSON***', _html_script_json(environment_catalog))
    index_html = index_html.replace('***ENVIRONMENT_ASSET_ORIGINS_JSON***', _html_script_json(getattr(request.app.state, 'pytincture_environment_asset_origins', [])))
    index_html = index_html.replace(
        "***APPLICATION_JSON***", _html_script_json(application)
    )
    index_html = index_html.replace("***APPLICATION***", str(safe_application))
    
    entrypoint_source = decode_python_source(secure_entrypoint.content)

    # Find the proper entrypoint class without importing browser code here.
    app_file_path = secure_entrypoint.path
    try:
        main_window_class = find_main_window_subclass(
            app_file_path,
            source_code=entrypoint_source,
        )
    except EntryPointDiscoveryError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    if main_window_class:
        # Use the discovered MainWindow subclass name as the entrypoint
        entrypoint = main_window_class
    else:
        # Resolve indirect/imported subclasses in the browser, where application
        # code already runs. Never import client modules into the server.
        entrypoint = ""
    index_html = index_html.replace(
        "***ENTRYPOINT_JSON***", _html_script_json(entrypoint)
    )
    index_html = index_html.replace("***ENTRYPOINT***", str(escape(entrypoint)))
    
    loading_title = application
    favicon_markup = ""
    loading_title = find_app_loading_title(
        app_file_path,
        application,
        source_code=entrypoint_source,
    )
    favicon_markup = build_app_favicon_markup(
        application,
        app_file_path,
        request_uuid=request_uuid,
        source_code=entrypoint_source,
    )
    index_html = index_html.replace(
        "***LOADING_TITLE_JSON***", _html_script_json(loading_title)
    )
    index_html = index_html.replace(
        "***LOADING_TITLE***", _html_script_json(loading_title)
    )
    index_html = index_html.replace("***FAVICON_LINK***", favicon_markup)
    index_html = index_html.replace("***REQUEST_UUID***", request_uuid)
    index_html = index_html.replace(
        "***CSRF_COOKIE_NAME_JSON***", _html_script_json(_CSRF_COOKIE)
    )
    # Generated clients, prebuilt ones included, read these at page load.
    index_html = index_html.replace(
        "***BFF_TIMEOUTS_JSON***",
        _html_script_json({
            "callSeconds": BFF_CALL_TIMEOUT_SECONDS,
            "streamIdleSeconds": BFF_STREAM_IDLE_TIMEOUT_SECONDS,
        }),
    )
    index_html = index_html.replace(
        "***DEV_WHEEL_VERSION***", _html_script_json(DEVELOPMENT_WIDGET_VERSION_TEXT)
    )
    index_html = index_html.replace(
        "***ENABLE_BACKEND_LOGGING***",
        _html_script_json(_browser_logging_available()),
    )
    index_html = index_html.replace(
        "***ENABLE_SERVICE_WORKER***",
        _html_script_json(os.getenv("PYTINCTURE_ENABLE_SERVICE_WORKER", "true").lower() == "true"),
    )

    index_html = index_html.replace(
        "***WIDGETSET_JSON***", _html_script_json(widgetset)
    )
    index_html = index_html.replace("***WIDGETSET***", str(escape(widgetset)))
    index_html = index_html.replace(
        "***WIDGET_ASSET_MANIFEST_JSON***",
        _html_script_json(widget_asset_manifest),
    )
    index_html = index_html.replace(
        "***BACKEND_WIDGET_SOURCES_JSON***",
        _html_script_json(backend_widget_sources),
    )
    index_html = index_html.replace(
        "***ALLOW_PUBLIC_WIDGET_INDEX***",
        _html_script_json(_widget_public_index_allowed(widgetset)),
    )
    return HTMLResponse(
        content=index_html,
        headers={
            "Cache-Control": "no-store, max-age=0",
            "Pragma": "no-cache",
        },
    )

def find_main_window_subclass(file_path, *, expected_digest=None, source_code=None):
    """
    Scans a Python file for a class that subclasses MainWindow.
    Returns the name of the first such class found, or None if no match.
    """
    if source_code is None:
        secure_source = read_contained_file(
            os.path.dirname(os.fspath(file_path)),
            os.path.basename(os.fspath(file_path)),
        )
        if expected_digest and secure_source.digest != expected_digest:
            raise EntryPointDiscoveryError(
                "Browser entrypoint source changed during discovery"
            )
        source_code = decode_python_source(secure_source.content)
    return _find_main_window(file_path, source_code=source_code, allow_browser_discovery=True)

def _find_app_string_setting(
    file_path, assignment_names, config_keys, *, source_code=None
):
    """
    Read a string setting from app source without importing the application.
    """
    return find_app_string_setting(
        file_path,
        assignment_names,
        config_keys,
        source_code=source_code,
    )


def find_app_loading_title(file_path, default_title, *, source_code=None):
    """
    Read APP_TITLE, APP_LOADING_TITLE, or the matching APP_CONFIG value.
    """
    return _find_app_string_setting(
        file_path,
        assignment_names=("APP_TITLE", "APP_LOADING_TITLE"),
        config_keys=("title", "loading_title"),
        source_code=source_code,
    ) or default_title


def _normalize_app_asset_path(value: Optional[str]) -> Optional[str]:
    return normalize_app_asset_path(value)


def _find_explicit_app_favicon(file_path, *, source_code=None) -> Optional[str]:
    configured = _find_app_string_setting(
        file_path,
        assignment_names=("APP_FAVICON",),
        config_keys=("favicon",),
        source_code=source_code,
    )
    return _normalize_app_asset_path(configured)


def find_app_favicon(file_path, *, source_code=None) -> Optional[str]:
    """
    Resolve an explicit favicon file/folder or a conventional favicon directory.
    """
    return _find_app_favicon_metadata(file_path, source_code=source_code)


_FAVICON_MIME_TYPES = {
    ".gif": "image/gif",
    ".ico": "image/x-icon",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".png": "image/png",
    ".svg": "image/svg+xml",
    ".webp": "image/webp",
}
_FAVICON_MANIFEST_NAMES = {
    "manifest.json",
    "manifest.webmanifest",
    "site.webmanifest",
}


def _is_favicon_asset(filename: str) -> bool:
    lowered = filename.lower()
    extension = os.path.splitext(lowered)[1]
    return (
        extension in _FAVICON_MIME_TYPES
        or lowered in _FAVICON_MANIFEST_NAMES
        or lowered == "browserconfig.xml"
    )


def _get_configured_favicon_root() -> Optional[str]:
    configured = os.getenv("PYTINCTURE_FAVICON_FOLDER", "").strip()
    if not configured:
        return None

    configured = os.path.expanduser(configured)
    if not os.path.isabs(configured):
        configured = os.path.join(get_modules_path(), configured)
    return os.path.realpath(configured)


def _get_configured_favicon_directory(application: str) -> Optional[str]:
    root = _get_configured_favicon_root()
    if not root or not os.path.isdir(root):
        return None

    try:
        validate_application_name(application)
        return resolve_contained_path(root, application, require_file=False)
    except (UnsafePath, ValueError):
        pass

    return root


def _find_favicon_assets_in_directory(directory: str) -> List[str]:
    assets = []
    with os.scandir(directory) as entries:
        for entry in sorted(entries, key=lambda item: item.name.lower()):
            if entry.is_file(follow_symlinks=False) and _is_favicon_asset(entry.name):
                assets.append(entry.name)
    return assets


def find_app_favicon_assets(file_path, *, source_code=None) -> List[str]:
    """Return the declared favicon file or supported files in its directory."""
    favicon_path = find_app_favicon(file_path, source_code=source_code)
    if not favicon_path:
        return []

    app_root = os.path.dirname(os.fspath(file_path))
    try:
        local_path = resolve_contained_path(
            app_root,
            favicon_path,
            require_file=False,
        )
    except UnsafePath:
        return [favicon_path]

    return [
        f"{favicon_path}/{filename}"
        for filename in _find_favicon_assets_in_directory(local_path)
    ]


def _favicon_size(filename: str) -> Optional[str]:
    match = re.search(r"(?<!\d)(\d{1,4})x(\d{1,4})(?!\d)", filename)
    if not match:
        return None
    return f"{match.group(1)}x{match.group(2)}"


def _build_favicon_tag(
    application: str,
    asset_path: str,
    *,
    asset_route: str = "appcode",
    request_uuid: Optional[str] = None,
) -> Optional[str]:
    favicon_url = (
        f"/{quote(application, safe='')}/{asset_route}/"
        f"{quote(asset_path, safe='/')}"
    )
    if request_uuid:
        favicon_url = f"{favicon_url}?uuid={quote(request_uuid, safe='')}"
    safe_url = escape(favicon_url)
    filename = os.path.basename(asset_path).lower()

    if filename in _FAVICON_MANIFEST_NAMES:
        return f'<link rel="manifest" href="{safe_url}">'
    if filename == "browserconfig.xml":
        return f'<meta name="msapplication-config" content="{safe_url}">'

    extension = os.path.splitext(filename)[1]
    mime_type = _FAVICON_MIME_TYPES.get(extension)
    if not mime_type:
        return None

    if filename.startswith("apple-touch-icon-precomposed"):
        relation = "apple-touch-icon-precomposed"
    elif filename.startswith("apple-touch-icon"):
        relation = "apple-touch-icon"
    elif "mask-icon" in filename or filename == "safari-pinned-tab.svg":
        relation = "mask-icon"
    else:
        relation = "icon"

    attributes = [f'rel="{relation}"', f'href="{safe_url}"', f'type="{mime_type}"']
    size = _favicon_size(filename)
    if size:
        attributes.append(f'sizes="{size}"')
    elif extension == ".svg":
        attributes.append('sizes="any"')
    return f"<link {' '.join(attributes)}>"


def build_app_favicon_markup(
    application: str,
    file_path,
    *,
    request_uuid: Optional[str] = None,
    source_code=None,
) -> str:
    """Generate browser favicon declarations for an application's assets."""
    configured_directory = None
    if _find_explicit_app_favicon(file_path, source_code=source_code) is None:
        configured_directory = _get_configured_favicon_directory(application)

    if configured_directory is not None:
        tags = [
            tag
            for asset_path in _find_favicon_assets_in_directory(configured_directory)
            if (
                tag := _build_favicon_tag(
                    application,
                    asset_path,
                    asset_route="favicon-assets",
                    request_uuid=request_uuid,
                )
            ) is not None
        ]
        if tags:
            return "\n    ".join(tags)

    tags = [
        tag
        for asset_path in find_app_favicon_assets(
            file_path, source_code=source_code
        )
        if (
            tag := _build_favicon_tag(
                application,
                asset_path,
                request_uuid=request_uuid,
            )
        ) is not None
    ]
    return "\n    ".join(tags)


@app.api_route(
    "/{application}/favicon-assets/{asset_name}",
    methods=["GET", "HEAD"],
    include_in_schema=False,
)
async def configured_favicon_asset(
    request: Request, application: str, asset_name: str
):
    """Serve a browser favicon asset from the launcher-configured directory."""
    if asset_name != os.path.basename(asset_name) or not _is_favicon_asset(asset_name):
        raise HTTPException(status_code=404, detail="Favicon asset not found")

    try:
        validate_application_name(application)
    except ValueError:
        raise HTTPException(status_code=404, detail="Favicon asset not found") from None

    release_public_asset = await _admit_public_asset(request, application)
    release_on_return = True
    try:
        try:
            await run_in_threadpool(
                stat_contained_file,
                get_modules_path(),
                f"{application}.py",
                max_bytes=APPCODE_MAX_FILE_BYTES,
            )
        except (OSError, UnsafePath):
            raise HTTPException(
                status_code=404,
                detail="Favicon asset not found",
            ) from None

        favicon_directory = _get_configured_favicon_directory(application)
        if favicon_directory is None:
            raise HTTPException(status_code=404, detail="Favicon asset not found")

        try:
            metadata = await run_in_threadpool(
                stat_contained_file, favicon_directory, asset_name
            )
        except (OSError, UnsafePath):
            raise HTTPException(status_code=404, detail="Favicon asset not found")
        if metadata.size > PUBLIC_ASSET_MAX_BYTES:
            raise HTTPException(
                status_code=413,
                detail="Favicon asset exceeds configured size limit",
            )
        response = await _public_file_response(
            request,
            favicon_directory,
            asset_name,
            metadata,
            max_bytes=PUBLIC_ASSET_MAX_BYTES,
            on_finish=release_public_asset,
        )
        release_on_return = False
        return response
    finally:
        if release_on_return:
            release_public_asset()


async def _authorize_api_documentation(request: Request) -> None:
    user = await require_authenticated_user(request)
    if not isinstance(user, dict) or user.get("is_authenticated") is not True:
        raise HTTPException(status_code=401, detail="Authentication required")


async def _api_documentation_modules(application: str) -> Set[str]:
    try:
        validate_application_name(application)
    except ValueError:
        raise HTTPException(status_code=404, detail="Application not found") from None
    return await run_in_threadpool(
        _application_bff_identifiers, application, get_modules_path()
    )


async def _api_documentation_title(application: str) -> str:
    def read_title():
        source = _read_application_entrypoint(application, get_modules_path())
        return find_app_loading_title(
            source.path, application.replace("_", " ").strip().title(),
            source_code=decode_python_source(source.content),
        )
    return await run_in_threadpool(read_title)


add_bff_docs_to_app(
    app,
    operations=reload_bff_registry(get_modules_path()),
    asset_uuid=FRONTEND_INSTANCE_UUID,
    docs_mode=API_DOCS_MODE,
    authorize=_authorize_api_documentation,
    application_modules=_api_documentation_modules,
    csrf_cookie_name=_CSRF_COOKIE,
    application_title=_api_documentation_title,
    public_operation=_public_bff_operation,
    docs_scope=API_DOCS_SCOPE,
    api_tokens_enabled=ENABLE_BFF_API_TOKENS,
    api_clients_enabled=bool(BFF_API_CLIENT_REGISTRY),
    public_token_required=REQUIRE_PUBLIC_BFF_TOKEN,
    session_cookie_name=_SESSION_COOKIE,
    include_session_methods_by_default=(ALLOW_DEVELOPMENT_AUTH_ORIGIN or ENABLE_DEV_EMAIL_LOGIN),
)
reload_mcp_tools()

# =================
# RUN THE APP
# =================
# Typically:
# uvicorn app:app --host 0.0.0.0 --port 8070
