"""Opt-in live hosting and manifest-driven environment bundles."""
from .manager import LiveMicroappManager, WheelArtifact, BrowserArtifact, read_sandbox_request
from .host import create_microapp_host
from .environment import EnvironmentMicroappManager
from .environment_manifest import empty_manifest
from .object_store import DirectoryObjectStore, S3ObjectStore
from pytincture.backend.platform_context import platform_permissions, sandbox_grants

__all__ = [
    "LiveMicroappManager", "WheelArtifact", "BrowserArtifact", "create_microapp_host",
    "EnvironmentMicroappManager", "empty_manifest", "DirectoryObjectStore", "S3ObjectStore",
    "platform_permissions", "sandbox_grants", "read_sandbox_request",
]
