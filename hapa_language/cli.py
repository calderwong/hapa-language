"""JSON CLI adapter. Domain commands are added behind this stable entry point."""

import argparse
import json
import sys
from typing import Any, Dict, Optional, Sequence

from . import NODE_ID, ORIGIN_NAMESPACE, __version__


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="hapa-language")
    parser.add_argument("command", nargs="?", default="about", choices=["about"])
    return parser


def _about() -> Dict[str, Any]:
    return {
        "ok": True,
        "node_id": NODE_ID,
        "origin_namespace": ORIGIN_NAMESPACE,
        "version": __version__,
        "status": "implementation_in_progress",
    }


def main(argv: Optional[Sequence[str]] = None) -> int:
    try:
        args = _parser().parse_args(argv)
        result = _about() if args.command == "about" else {"ok": False, "error": "unsupported"}
        sys.stdout.write(json.dumps(result, ensure_ascii=False, sort_keys=True) + "\n")
        return 0 if result.get("ok") else 1
    except Exception as exc:  # pragma: no cover - final adapter boundary
        sys.stderr.write(json.dumps({"ok": False, "error": {"code": "cli_error", "message": str(exc)}}) + "\n")
        return 1
