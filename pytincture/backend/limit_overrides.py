"""Declared per-class/per-method BFF limits and their operator ceilings."""

from __future__ import annotations

import json
import math
import re
from dataclasses import dataclass
from typing import Any, Callable, Mapping


@dataclass(frozen=True)
class _Limit:
    setting: str
    kind: str  # "bytes", "count" or "seconds"


_MIB = 1024 * 1024
LIMITS: Mapping[str, _Limit] = {
    "request_max_depth": _Limit("BFF_REQUEST_MAX_DEPTH", "count"),
    "request_max_items": _Limit("BFF_REQUEST_MAX_ITEMS", "count"),
    # Raising either upload limit moves authorization before the body is read.
    "request_max_bytes": _Limit("BFF_REQUEST_MAX_BYTES", "bytes"),
    "request_ingress_timeout_seconds": _Limit("BFF_REQUEST_INGRESS_TIMEOUT_SECONDS", "seconds"),
    "result_max_bytes": _Limit("BFF_RESULT_MAX_BYTES", "bytes"),
    "result_max_depth": _Limit("BFF_RESULT_MAX_DEPTH", "count"),
    "result_max_items": _Limit("BFF_RESULT_MAX_ITEMS", "count"),
    "call_timeout_seconds": _Limit("BFF_CALL_TIMEOUT_SECONDS", "seconds"),
    "stream_max_bytes": _Limit("BFF_STREAM_MAX_BYTES", "bytes"),
    "stream_max_items": _Limit("BFF_STREAM_MAX_ITEMS", "count"),
    "stream_max_seconds": _Limit("BFF_STREAM_MAX_SECONDS", "seconds"),
    "stream_idle_timeout_seconds": _Limit("BFF_STREAM_IDLE_TIMEOUT_SECONDS", "seconds"),
    "stream_write_timeout_seconds": _Limit("BFF_STREAM_WRITE_TIMEOUT_SECONDS", "seconds"),
    # CPU time for one isolated-process child; trusted-thread mode has no CPU limit.
    "isolated_cpu_seconds": _Limit("BFF_ISOLATED_CPU_SECONDS", "seconds"),
}
# Raising these lets a caller hold an upload slot longer or send more, so they
# can only be raised up to an explicit BFF_LIMIT_CEILINGS entry.
CEILING_REQUIRED = frozenset({"request_max_bytes", "request_ingress_timeout_seconds"})
# Depth checks recurse, so an operator ceiling must stay well inside Python's
# recursion limit.
_MAX_DEPTH_CEILING = 128
_SIZE = re.compile(r"([0-9]{1,12})(B|KiB|MiB|GiB)")
_UNITS = {"B": 1, "KiB": 1024, "MiB": _MIB, "GiB": 1024 * _MIB}


def _parse_value(name: str, value: Any) -> int | float:
    kind = LIMITS[name].kind
    if kind == "bytes" and isinstance(value, str):
        match = _SIZE.fullmatch(value)
        if match is None:
            raise ValueError(
                f"{name} must be an integer or a size such as '200MiB' (B, KiB, MiB, GiB)"
            )
        value = int(match.group(1)) * _UNITS[match.group(2)]
    if kind == "seconds":
        if type(value) not in (int, float) or not math.isfinite(value) or value <= 0:
            raise ValueError(f"{name} must be a finite number greater than zero")
        return float(value)
    if type(value) is not int or value <= 0:
        raise ValueError(f"{name} must be an integer greater than zero")
    return value


def parse_limits(values: Mapping[str, Any], *, owner: str = "bff_limits") -> dict[str, int | float]:
    """Validate declared limits into canonical numbers."""
    unknown = sorted(str(name) for name in values if name not in LIMITS)
    if unknown:
        raise ValueError(f"{owner} does not support: {', '.join(unknown)}")
    return {name: _parse_value(name, value) for name, value in values.items()}


def parse_limit_ceilings(value: str | Mapping[str, Any] | None) -> dict[str, int | float]:
    """Return the ceilings the operator configured; unset limits have none."""
    if isinstance(value, str):
        try:
            value = json.loads(value) if value.strip() else {}
        except json.JSONDecodeError as exc:
            raise ValueError("bff_limit_ceilings must be a JSON object") from exc
    value = {} if value is None else value
    if not isinstance(value, Mapping):
        raise ValueError("bff_limit_ceilings must be a JSON object")
    configured = parse_limits(value, owner="bff_limit_ceilings")
    for name, ceiling in configured.items():
        if name.endswith("_max_depth") and ceiling > _MAX_DEPTH_CEILING:
            raise ValueError(f"bff_limit_ceilings {name} cannot exceed {_MAX_DEPTH_CEILING}")
    return configured


def canonical_limit_ceilings(value: str | Mapping[str, Any] | None) -> str:
    """Return configured ceilings as stable JSON, or an empty string."""
    configured = parse_limit_ceilings(value)
    return json.dumps(configured, sort_keys=True) if configured else ""


@dataclass(frozen=True)
class BFFCallLimits:
    """The limits that apply to one BFF call."""

    request_max_depth: int
    request_max_items: int
    request_max_bytes: int
    request_ingress_timeout_seconds: float
    result_max_bytes: int
    result_max_depth: int
    result_max_items: int
    call_timeout_seconds: float
    stream_max_bytes: int
    stream_max_items: int
    stream_max_seconds: float
    stream_idle_timeout_seconds: float
    stream_write_timeout_seconds: float
    isolated_cpu_seconds: float


class LimitPolicy:
    """Resolve declarations against live global values and ceilings."""

    def __init__(
        self,
        global_value: Callable[[str], int | float],
        ceilings: Mapping[str, int | float],
        *,
        lower_only: bool = False,
        hard_caps: Mapping[str, str] | None = None,
    ):
        # Looked up per call: global settings stay authoritative.
        self._global_value = global_value
        self._ceilings = dict(ceilings)
        self.lower_only = lower_only
        # Settings no declaration may exceed, whatever the ceilings say, such
        # as MAX_REQUEST_BODY_BYTES, which rejects larger bodies before any
        # BFF limit applies.
        self._hard_caps = dict(hard_caps or {})

    def _limit_ceiling(self, name: str) -> int | float:
        current = self._global_value(LIMITS[name].setting)
        if self.lower_only:
            return current
        if name in self._ceilings:
            # An operator ceiling caps declarations, and never invalidates the
            # deployment's own global value.
            return max(current, self._ceilings[name])
        if name in CEILING_REQUIRED:
            return current
        if name.endswith("_max_depth"):
            # Depth checks recurse, so the fixed cap still applies.
            return max(current, _MAX_DEPTH_CEILING)
        # Without a ceiling, a declaration may raise the global value freely.
        return math.inf

    def ceiling(self, name: str) -> int | float:
        ceiling = self._limit_ceiling(name)
        if name in self._hard_caps:
            ceiling = min(ceiling, self._global_value(self._hard_caps[name]))
        return ceiling

    def violations(self, operation: Mapping[str, Any]) -> list[str]:
        """Describe each declared limit above its ceiling or hard cap."""
        found = []
        for name, value in operation.get("limits", {}).items():
            if value <= self.ceiling(name):
                continue
            ceiling = self._limit_ceiling(name)
            if value <= ceiling:  # Within the ceiling, so over the hard cap.
                setting = self._hard_caps[name]
                found.append(f"{name}={value} exceeds {self._global_value(setting)} "
                             f"({setting}, the server's hard cap)")
            elif name in CEILING_REQUIRED and name not in self._ceilings and not self.lower_only:
                found.append(f"{name}={value} exceeds {ceiling} ({LIMITS[name].setting}); "
                             f"raising it needs a {name} entry in BFF_LIMIT_CEILINGS")
            else:
                found.append(f"{name}={value} exceeds {ceiling} ({LIMITS[name].setting})")
        return found

    def resolve(self, operation: Mapping[str, Any]) -> BFFCallLimits:
        declared = operation.get("limits", {})
        return BFFCallLimits(**{
            name: (
                min(declared[name], self.ceiling(name))
                if name in declared
                else self._global_value(limit.setting)
            )
            for name, limit in LIMITS.items()
        })
