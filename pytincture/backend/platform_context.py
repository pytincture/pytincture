"""What the hosting platform granted the current BFF call (experimental).

BFF code reads these; the browser can never set them.
"""

from __future__ import annotations

import contextvars
import json
import os
from copy import deepcopy
from typing import Any

SANDBOX_GRANTS_ENV = "PYTINCTURE_SANDBOX_GRANTS"
_PERMISSIONS: contextvars.ContextVar = contextvars.ContextVar(
    "pytincture_platform_permissions", default=None
)


def platform_permissions() -> Any:
    """The signed-in user's permissions in this microapp, or None.

    The host app supplies them for each call through the ``permissions``
    callback of ``create_microapp_host``. Values are JSON (dicts, lists, ...).
    """
    return deepcopy(_PERMISSIONS.get())


def sandbox_grants() -> dict | None:
    """The access this release's sandbox was granted, or None when not sandboxed."""
    raw = os.environ.get(SANDBOX_GRANTS_ENV)
    return json.loads(raw) if raw else None


def _set_platform_permissions(value: Any) -> None:
    _PERMISSIONS.set(value)
