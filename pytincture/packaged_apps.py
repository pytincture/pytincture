"""Explicit, deployment-owned application discovery from installed wheels.

This module never downloads, installs, or automatically activates packages.
"""
from __future__ import annotations

import argparse
from dataclasses import dataclass, replace
import hashlib
from importlib import metadata
import json
from pathlib import Path, PurePosixPath
import re

from packaging.specifiers import SpecifierSet
from packaging.utils import canonicalize_name

from .backend.safe_paths import validate_application_name

MANIFEST = "pytincture-app.json"


def _relative(value):
    if not isinstance(value, str) or not value or "\\" in value:
        raise ValueError("App paths must be relative POSIX paths")
    path = PurePosixPath(value)
    if path.is_absolute() or any(p in {"", ".", ".."} for p in value.split("/")):
        raise ValueError("App paths must stay inside the package")
    return path


def _file(root, name):
    relative = _relative(name)
    path = root.joinpath(*relative.parts)
    if any(parent.is_symlink() for parent in (path, *path.parents)):
        raise ValueError("Packaged app paths must not contain symlinks")
    if not path.is_file() or not path.resolve().is_relative_to(root.resolve()):
        raise ValueError(f"Missing packaged app file: {name}")
    return path


def _digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def _sandbox_declaration(value):
    """The access a microapp asks for in a sandbox, as a SandboxPolicy."""
    from .backend.sandbox import SandboxPolicy

    return SandboxPolicy.from_value(value)


def build_app_manifest(modules_path, application, *, requires_pytincture=">=1.0.2,<2",
                       bff_manifest=None, sandbox=None):
    """Inventory a dedicated app resource directory before building its wheel.

    ``sandbox`` declares the access a live microapp needs when sandboxed: the
    same keys as ``SandboxPolicy``. The platform grants it at install, and
    never more than this.
    """
    validate_application_name(application)
    declaration = None if sandbox is None else _sandbox_declaration(sandbox).to_dict()
    SpecifierSet(requires_pytincture)
    root = Path(modules_path).absolute()
    _file(root, f"{application}.py")
    if bff_manifest is not None:
        _file(root, bff_manifest)
    files = {}
    for path in sorted(root.rglob("*")):
        if path.is_symlink():
            raise ValueError("Packaged app paths must not contain symlinks")
        if path.is_file() and path.name != MANIFEST and "__pycache__" not in path.parts and path.suffix != ".pyc":
            name = path.relative_to(root).as_posix()
            files[name] = _digest(_file(root, name))
    if not files or len(files) > 10000:
        raise ValueError("Packaged app inventory must contain 1–10000 files")
    document = {"schema": 1, "application": application,
                "requires_pytincture": requires_pytincture,
                "bff_manifest": bff_manifest, "files": files}
    if declaration is not None:
        document["sandbox"] = declaration
    target = root / MANIFEST
    if target.is_symlink():
        raise ValueError("Manifest must not be a symlink")
    target.write_text(json.dumps(document, indent=2, sort_keys=True) + "\n")
    return target


@dataclass(frozen=True)
class PackagedApplication:
    distribution: str
    version: str
    application: str
    modules_path: Path
    bff_manifest: Path | None
    # What the app declares it needs when sandboxed; None when it declares nothing.
    sandbox: object = None


def load_packaged_app(distribution, *, expected_version=None, path=None):
    """Verify one explicitly selected installed distribution without importing it.

    The deployment must authenticate/approve the wheel itself. Inventory hashes
    detect incomplete or changed files; they are not publisher signatures.
    With ``path``, the distribution is looked up only in those folders, which
    need not be on ``sys.path``.
    """
    if path is None:
        return _load_distribution(metadata.distribution(distribution), expected_version=expected_version)
    wanted = canonicalize_name(distribution)
    found = [dist for dist in metadata.distributions(path=list(path))
             if canonicalize_name(dist.metadata["Name"]) == wanted]
    if len(found) != 1:
        raise ValueError(f"Expected exactly one installed {distribution} distribution, found {len(found)}")
    return _load_distribution(found[0], expected_version=expected_version)


def _load_distribution(dist, *, expected_version=None):
    """Verify an explicitly located distribution (including a staged wheel)."""
    from . import __version__

    if expected_version is not None and dist.version != expected_version:
        raise ValueError("Installed microapp version does not match environment selection")
    inventory = list(dist.files or ())
    manifests = [p for p in inventory if p.name == MANIFEST]
    if len(manifests) != 1:
        raise ValueError("Distribution must contain exactly one pytincture-app.json")
    manifest_entry = manifests[0]
    _relative(str(manifest_entry))
    manifest_path = Path(dist.locate_file(manifest_entry)).absolute()
    root = manifest_path.parent
    _file(root, MANIFEST)
    if manifest_path.stat().st_size > 4 * 1024 * 1024:
        raise ValueError("App manifest exceeds 4 MiB")
    doc = json.loads(manifest_path.read_text())
    keys = {"schema", "application", "requires_pytincture", "bff_manifest", "files"}
    if not isinstance(doc, dict) or set(doc) - {"sandbox"} != keys or type(doc["schema"]) is not int or doc["schema"] != 1:
        raise ValueError("Invalid packaged app manifest schema")
    sandbox = _sandbox_declaration(doc["sandbox"]) if "sandbox" in doc else None
    validate_application_name(doc["application"])
    if __version__ not in SpecifierSet(doc["requires_pytincture"]):
        raise ValueError("Microapp requires a different Pytincture version")
    files = doc["files"]
    if not isinstance(files, dict) or not 1 <= len(files) <= 10000:
        raise ValueError("Invalid packaged app inventory")
    recorded = {str(p) for p in inventory}
    prefix = manifest_entry.parent
    for name, digest in files.items():
        path = _file(root, name)
        if str(prefix / name) not in recorded:
            raise ValueError(f"App file is not owned by the distribution: {name}")
        if not isinstance(digest, str) or not re.fullmatch(r"[a-f0-9]{64}", digest) or _digest(path) != digest:
            raise ValueError(f"Packaged app integrity check failed: {name}")
    for entry in inventory:
        try:
            relative = PurePosixPath(str(entry)).relative_to(prefix)
        except ValueError:
            continue
        if str(relative) == MANIFEST or "__pycache__" in relative.parts or relative.suffix == ".pyc":
            continue
        if str(relative) not in files:
            raise ValueError(f"Uninventoried file in app directory: {relative}")
    if f'{doc["application"]}.py' not in files:
        raise ValueError("Application entrypoint is not inventoried")
    bff = doc["bff_manifest"]
    if bff is not None and (not isinstance(bff, str) or bff not in files):
        raise ValueError("BFF manifest is not inventoried")
    return PackagedApplication(dist.metadata["Name"], dist.version, doc["application"], root,
                               _file(root, bff) if bff else None, sandbox)


def create_packaged_app(distribution, config=None, *, expected_version=None, path=None):
    """Create the normal FastAPI service using a verified installed app root.

    All authentication, host, storage and delivery settings remain deployment
    configuration. App manifests cannot set them.
    """
    from .configuration import PytinctureConfig
    from .factory import create_app

    packaged = load_packaged_app(distribution, expected_version=expected_version, path=path)
    if config is None:
        config = PytinctureConfig.from_env()
    elif not isinstance(config, PytinctureConfig):
        raise TypeError("config must be PytinctureConfig or None")
    resolved = replace(config, modules_path=str(packaged.modules_path),
                       default_application=packaged.application,
                       bff_prebuilt_manifest=str(packaged.bff_manifest) if packaged.bff_manifest else None)
    app = create_app(resolved)
    app.state.pytincture_packaged_app = packaged
    return app


def main():
    parser = argparse.ArgumentParser(description="Inventory an app resource directory before wheel build")
    parser.add_argument("--modules-path", required=True)
    parser.add_argument("--application", required=True)
    parser.add_argument("--requires-pytincture", default=">=1.0.2,<2")
    parser.add_argument("--bff-manifest")
    parser.add_argument("--sandbox", metavar="FILE",
                        help="JSON file declaring the access the app needs when sandboxed")
    args = parser.parse_args()
    sandbox = None
    if args.sandbox is not None:
        sandbox = json.loads(Path(args.sandbox).read_text())
    print(build_app_manifest(args.modules_path, args.application,
                            requires_pytincture=args.requires_pytincture,
                            bff_manifest=args.bff_manifest, sandbox=sandbox))


if __name__ == "__main__":
    main()
