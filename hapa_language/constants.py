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


def state_root() -> Path:
    configured = os.environ.get(STATE_ENV)
    if configured:
        return Path(os.path.abspath(os.fspath(Path(configured).expanduser())))
    return Path.home() / ".hapa-language"
