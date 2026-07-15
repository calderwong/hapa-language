"""Stable Hapa Language identifiers and runtime defaults."""

import os
from pathlib import Path

NODE_ID = "hapa-language-node"
ORIGIN_NAMESPACE = "hapa.language"
CONTRACT_VERSION = "hapa.language.operation-result.v1"
SCHEMA_VERSION = "hapa.language.v1"
DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 8893
STATE_ENV = "HAPA_LANGUAGE_STATE_ROOT"


def project_root() -> Path:
    return Path(__file__).resolve().parent.parent


def asset_root(name: str) -> Path:
    """Return one immutable application asset directory.

    Installed wheels use the build-generated package assets.  A source
    checkout falls back to the repository layout so contributors edit one
    canonical copy.  Callers must use a closed asset name, never user input.
    """

    if name not in {"data", "web", "schemas", "docs", "sidecar"}:
        raise ValueError("unknown application asset")
    packaged = Path(__file__).resolve().parent / "_assets" / name
    if packaged.is_dir() and not packaged.is_symlink():
        return packaged
    source = project_root() / name
    if source.is_dir() and not source.is_symlink():
        return source
    raise RuntimeError("required application asset is unavailable")


def state_root() -> Path:
    configured = os.environ.get(STATE_ENV)
    if configured:
        return Path(os.path.abspath(os.fspath(Path(configured).expanduser())))
    return Path.home() / ".hapa-language"
