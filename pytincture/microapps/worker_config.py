"""What a live microapp worker starts with: never the platform's secrets.

The host verifies every caller and forwards only the identity
(docs/plan-host-verified-identity.md, D-8 and D-9). So a worker needs no
session key, provider secret or login configuration of the host's. It gets:

- the ``PytinctureConfig`` fields in ``WORKER_CONFIG_FIELDS``, all non-secret;
- the framework settings in ``WORKER_PASSTHROUGH`` that aren't fields;
- a fresh random session key, used only for its own tokens and fairness keys;
- the release's approved settings, which its BFF code reads from ``os.environ``.

Every field is either here or in ``WITHHELD_CONFIG_FIELDS``. A test checks
that, so a new field can't reach workers until someone decides it should.
"""
from __future__ import annotations

import json
import os
import re
import secrets
from dataclasses import fields

from pytincture.configuration import PytinctureConfig

WORKER_CONFIG_FIELDS = (
    "modules_path", "require_readonly_modules_path", "default_application", "browser_runtime",
    "delivery_mode", "allow_runtime_selection", "enable_service_worker", "favicon_folder",
    "cors_allowed_origins", "browser_connect_origins", "browser_script_origins",
    "browser_style_origins", "browser_font_origins", "browser_frame_origins",
    "browser_allow_blob_frames", "allow_camera", "allow_microphone", "allow_geolocation",
    "allow_payment", "allowed_hosts", "canonical_origin", "application_admission",
    "session_max_age_seconds", "session_absolute_max_age_seconds", "session_https_only",
    "session_same_site", "cookie_namespace", "session_max_claim_count",
    "session_max_identity_bytes", "session_max_cookie_bytes", "max_request_body_bytes",
    "enable_browser_logs", "allow_noauth_browser_logs", "browser_log_max_bytes",
    "browser_log_rate_limit_attempts", "browser_log_rate_limit_window_seconds",
    "api_docs_mode", "api_docs_scope", "enable_bff_api_tokens", "require_public_bff_token",
    "diagnostic_details_mode", "uvicorn_access_log",
    "bff_call_timeout_seconds", "bff_max_concurrency", "bff_max_queue", "bff_queue_timeout_seconds",
    "bff_request_ingress_timeout_seconds", "bff_request_ingress_max_concurrency",
    "bff_request_ingress_max_concurrency_per_peer", "bff_request_ingress_max_queue",
    "bff_request_ingress_queue_timeout_seconds", "bff_request_max_bytes", "bff_request_max_depth",
    "bff_request_max_items", "bff_result_max_bytes", "bff_result_max_depth", "bff_result_max_items",
    "bff_limit_ceilings", "bff_limits_lower_only", "bff_execution_mode",
    "bff_sandbox_scratch_path", "bff_sandbox_scratch_max_bytes", "bff_sandbox_scratch_max_files",
    "bff_sandbox_import_paths", "bff_sandbox_policy", "bff_cache_revalidation",
    "bff_prebuilt_manifest", "bff_async_execution_mode", "bff_isolated_max_concurrency",
    "bff_isolated_max_per_user", "bff_isolated_cpu_seconds", "bff_isolated_memory_bytes",
    "bff_stream_max_seconds", "bff_stream_max_bytes", "bff_stream_max_items",
    "bff_stream_idle_timeout_seconds", "bff_stream_write_timeout_seconds",
    "appcode_max_files", "appcode_max_file_bytes", "appcode_max_total_bytes",
    "appcode_cache_entries", "appcode_cache_max_bytes", "appcode_cache_validation_timeout_seconds",
    "bff_application_graph_cache_entries", "bff_application_graph_max_directories",
    "bff_application_graph_max_scanned_files", "appcode_build_max_concurrency",
    "appcode_build_queue_timeout_seconds", "appcode_download_max_concurrency",
    "appcode_download_max_concurrency_per_peer", "appcode_download_max_queue",
    "appcode_download_queue_timeout_seconds", "appcode_download_max_seconds",
    "appcode_download_write_timeout_seconds", "appcode_prebuilt_directory",
    "require_prebuilt_appcode", "public_asset_authorization_cache_entries",
    "public_asset_max_bytes", "public_asset_max_concurrency",
    "public_asset_max_concurrency_per_peer", "public_asset_max_queue",
    "public_asset_queue_timeout_seconds", "public_asset_rate_limit_attempts",
    "public_asset_rate_limit_window_seconds", "public_asset_max_seconds",
    "public_asset_write_timeout_seconds", "dev_wheel_version", "public_widget_wheel_max_bytes",
    "public_widget_wheel_digest_cache_entries", "public_widget_wheel_max_concurrency",
    "public_widget_wheel_max_queue", "public_widget_wheel_queue_timeout_seconds",
    "public_widget_wheel_rate_limit_attempts", "public_widget_wheel_rate_limit_window_seconds",
    "widget_trust_policy", "widget_public_index_allowlist", "readiness_cache_ttl_seconds",
    "trusted_proxy_headers", "allow_development_auth_origin", "log_level",
)

# Never sent. Login and its limits, provider and SAML settings, keys and tokens,
# shared stores and MCP all stay at the host, which does the verifying. Replay
# proofs don't run on live routes (plan D-15), and the login flags are replaced
# by one derived flag (see worker_config()).
WITHHELD_CONFIG_FIELDS = (
    "enable_user_login", "enable_dev_email_login", "enable_google_auth", "enable_microsoft_auth",
    "enable_saml_auth", "google_client_id", "google_client_secret", "microsoft_client_id",
    "microsoft_client_secret", "microsoft_tenant_id", "microsoft_allow_multitenant",
    "oauth_initiation_rate_limit_attempts", "oauth_callback_rate_limit_attempts",
    "oauth_rate_limit_window_seconds", "oauth_exchange_max_concurrency", "oauth_exchange_max_queue",
    "oauth_exchange_queue_timeout_seconds", "oauth_exchange_timeout_seconds",
    "oauth_connect_timeout_seconds", "oauth_read_timeout_seconds", "oauth_write_timeout_seconds",
    "oauth_pool_timeout_seconds", "saml_providers", "saml_idp_entity_id", "saml_idp_sso_url",
    "saml_idp_x509_cert", "saml_transaction_ttl_seconds", "saml_response_max_bytes",
    "saml_acs_rate_limit_attempts", "saml_acs_rate_limit_window_seconds",
    "saml_validation_max_concurrency", "saml_validation_max_queue",
    "saml_validation_queue_timeout_seconds", "saml_validation_timeout_seconds",
    "saml_public_rate_limit_attempts", "saml_public_rate_limit_window_seconds",
    "saml_public_max_concurrency", "saml_public_max_queue", "saml_public_queue_timeout_seconds",
    "saml_public_timeout_seconds", "saml_metadata_cache_entries", "session_secret",
    "previous_session_secrets", "auth_request_ingress_max_concurrency",
    "auth_request_ingress_max_concurrency_per_peer", "auth_request_ingress_max_queue",
    "auth_request_ingress_queue_timeout_seconds", "auth_request_ingress_total_timeout_seconds",
    "auth_request_ingress_idle_timeout_seconds", "bff_api_client_registry",
    "diagnostic_operator_token", "login_rate_limit_attempts", "login_rate_limit_window_seconds",
    "login_email_max_chars", "login_password_max_chars", "login_csrf_ttl_seconds",
    "password_hash_max_concurrency", "password_hash_queue_timeout_seconds",
    "password_hash_timeout_seconds", "remote_store_timeout_seconds",
    "remote_store_failure_threshold", "remote_store_cooldown_seconds", "remote_store_max_concurrency",
    "remote_store_max_queue", "remote_store_queue_timeout_seconds", "enable_bff_replay_tokens",
    "bff_replay_token_batch_size", "bff_replay_token_low_watermark", "bff_replay_token_ttl_seconds",
    "bff_replay_issue_session_limit", "bff_replay_issue_peer_limit", "bff_replay_issue_worker_limit",
    "bff_replay_issue_window_seconds", "bff_replay_local_max_tokens",
    "bff_replay_local_max_tokens_per_session", "bff_replay_require_shared_store",
    "use_redis_instance", "redis_url", "redis_token", "enable_mcp", "mcp_tools", "mcp_allowed_hosts",
    "mcp_allowed_origins", "mcp_jwt_jwks_uri", "mcp_jwt_public_key", "mcp_jwt_issuer",
    "mcp_jwt_audience", "mcp_jwt_algorithm", "mcp_allow_legacy_timeless_tokens",
    "mcp_jwt_clock_skew_seconds", "mcp_jwt_max_token_age_seconds",
    "mcp_jwt_max_token_lifetime_seconds", "environment",
    # Workers serve plain HTTP on loopback; TLS is the host's.
    "tls_hybrid",
)

# Framework settings that aren't config fields, from the host's `environment`.
# The rest of that passthrough, such as password hashes and user lists, stays.
WORKER_PASSTHROUGH = (
    "ALLOWED_NOAUTH_CLASSCALLS", "BFF_POLICY_HOOK_PATH", "BFF_DOCS_PATH", "BFF_DOCS_TITLE",
    "PYTINCTURE_BROWSER_FILES", "PYTINCTURE_PUBLIC_ASSET_PATHS",
)

# The only variables of the host's own process environment a worker inherits.
PROCESS_ENVIRONMENT = ("PATH", "LANG", "LC_ALL", "TZ", "TMPDIR")

SETTINGS_MAX_BYTES = 64 * 1024
_SETTING_NAME = re.compile(r"[A-Z][A-Z0-9_]*")
# Names the framework or the interpreter reads, which an app setting can't take.
_RESERVED = frozenset(
    {definition.metadata["env"] for definition in fields(PytinctureConfig) if "env" in definition.metadata}
    | set(WORKER_PASSTHROUGH) | set(PROCESS_ENVIRONMENT)
    | {"SECRET_KEY", "ALLOWED_EMAILS", "AUTH_PASSWORD_HASHES", "AUTH_SESSION_CLAIM_KEYS",
       "AUTH_USER_AUTHENTICATOR", "AUTH_USER_CLAIMS", "DEFAULT_APP_USERS", "LOGIN_HELP_TEXT",
       "HOME", "SHELL", "USER", "PWD"}
)
_RESERVED_PREFIXES = ("PYTINCTURE_", "PYTHON", "LD_", "SAML_", "AUTH_", "BFF_")


def validate_settings(settings) -> dict[str, str]:
    """A release's approved settings, checked (plan D-9). None means no settings."""
    if settings is None:
        return {}
    if not isinstance(settings, dict):
        raise ValueError("Microapp settings must be a JSON object of strings")
    for name, value in settings.items():
        if not isinstance(name, str) or not _SETTING_NAME.fullmatch(name):
            raise ValueError(f"Microapp setting name {name!r} must match [A-Z][A-Z0-9_]*")
        if name in _RESERVED or name.startswith(_RESERVED_PREFIXES):
            raise ValueError(f"Microapp setting {name} is reserved for the framework")
        if not isinstance(value, str) or "\x00" in value:
            raise ValueError(f"Microapp setting {name} must be a string without NUL characters")
    size = len(json.dumps(settings, sort_keys=True, ensure_ascii=False).encode())
    if size > SETTINGS_MAX_BYTES:
        raise ValueError(f"Microapp settings exceed {SETTINGS_MAX_BYTES} bytes")
    return dict(sorted(settings.items()))


def worker_config(config: PytinctureConfig) -> dict[str, str]:
    """The worker's config: allowed fields and passthrough, and its own random session key."""
    host = config.to_environ()
    env_names = {definition.name: definition.metadata.get("env") for definition in fields(PytinctureConfig)}
    result = {env_names[name]: host[env_names[name]] for name in WORKER_CONFIG_FIELDS
              if env_names[name] in host}
    result.update({name: host[name] for name in WORKER_PASSTHROUGH if name in host})
    # Authentication is on in the worker when it is at the host, so protected
    # methods need a caller; the host is what signs people in.
    providers = (config.enable_google_auth, config.enable_microsoft_auth, config.enable_saml_auth)
    signs_in = config.enable_user_login or any(providers)
    result["ENABLE_USER_LOGIN"] = "true" if signs_in else "false"
    # A development host keeps its loopback-only rules in the worker too.
    development = config.enable_user_login and config.enable_dev_email_login and not any(providers)
    result["ENABLE_DEV_EMAIL_LOGIN"] = "true" if development else "false"
    result["SAML_SECRET_KEY"] = secrets.token_urlsafe(32)
    return result


def worker_environment(settings: dict[str, str]) -> dict[str, str]:
    """The worker's process environment: a few host variables, then the approved settings."""
    return {**{name: os.environ[name] for name in PROCESS_ENVIRONMENT if name in os.environ}, **settings}
