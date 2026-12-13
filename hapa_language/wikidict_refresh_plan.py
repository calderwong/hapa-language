"""Source-only portion of the WikiDict refresh observability work.

ADR 0009 is the portable authority for planned inputs. Unlike the native
current-refresh projection (c90180b), this never inspects machine-local
capacity receipts, stores, activation pointers, or a current refresh job.
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any, Dict

from .constants import asset_root

ADR = "docs/adr/wikidict-refresh-decision.v1.json"
ADR_SHA256 = "20e36315e7247fd0e689e3fa63744388ec2424742de7211649630b59464a41d2"


class WikiDictRefreshPlanError(RuntimeError):
    """The packaged decision is missing, unreadable, or modified."""


def read_wikidict_refresh_plan() -> Dict[str, Any]:
    try:
        path = asset_root("docs") / Path(ADR).relative_to("docs")
        with path.open("rb") as handle:
            payload = handle.read(65537)
    except (OSError, RuntimeError) as exc:
        raise WikiDictRefreshPlanError("Pinned refresh decision unavailable") from exc
    digest = hashlib.sha256(payload).hexdigest()
    if len(payload) > 65536 or digest != ADR_SHA256:
        raise WikiDictRefreshPlanError("Pinned refresh decision did not match")
    source = json.loads(payload)
    artifacts = source["selected_artifacts"]
    by_language = [
        {
            "language": lang,
            "pinned_files": sum(row["language"] == lang for row in artifacts),
            "pinned_compressed_bytes": sum(row["bytes"] for row in artifacts if row["language"] == lang),
        }
        for lang in source["languages"]
    ]
    return {
        "ok": True,
        "schema": "hapa.language.wikidict-refresh-plan.v1",
        "scope": "pinned-source-plan-not-runtime-status",
        "decision_id": source["decision_id"],
        "source": {"path": ADR, "sha256": digest},
        "snapshot_date": source["snapshot_date"],
        "planned_route": source["selected_route"],
        "planned_artifacts": len(artifacts),
        "planned_compressed_bytes": sum(row["bytes"] for row in artifacts),
        "by_language": by_language,
        "relation": source["truth_boundary"]["relation"],
        "missing_relation": source["truth_boundary"]["missing_relation"],
        "acquisition": "not_observed",
        "activation": "not_observed",
        "capacity": "not_checked",
    }
