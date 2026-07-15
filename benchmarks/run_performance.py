#!/usr/bin/env python3
"""Run the bounded Prototype 0.1 engineering performance contract.

The default profile is intentionally synthetic and workstation-scale. It is a
regression signal for this prototype, not a capacity plan or production SLO.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import platform
import resource
import stat
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Iterable, List, Mapping, Sequence


ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from benchmarks.fixtures import (  # noqa: E402
    DEFAULT_FIXTURE_IDENTITIES,
    build_synthetic_catalog,
    event_fixture_digest,
    peer_fixture_digest,
    synthetic_peer_snapshot,
    synthetic_private_events,
)
from hapa_language.peer_snapshots import PeerSnapshotStore  # noqa: E402
from hapa_language.service import HapaLanguageService  # noqa: E402
from hapa_language.storage import Storage  # noqa: E402


REPORT_SCHEMA = "hapa.language.performance-report.v1"
INPUT_MANIFEST_SCHEMA = "hapa.language.performance-input-manifest.v1"
DEFAULT_DATASET = {
    "startup_repetitions": 7,
    "warm_read_repetitions": 31,
    "catalog_cards": 99,
    "catalog_repetitions": 5,
    "history_events": 5000,
    "history_projection_state_bytes": 512,
    "peer_snapshots": 100,
    "peer_objects_per_snapshot": 25,
    "browser_cards": 1000,
    "browser_model_iterations": 21,
    "browser_render_iterations": 9,
}
QUICK_DATASET = {
    "startup_repetitions": 3,
    "warm_read_repetitions": 5,
    "catalog_cards": 20,
    "catalog_repetitions": 2,
    "history_events": 100,
    "history_projection_state_bytes": 128,
    "peer_snapshots": 5,
    "peer_objects_per_snapshot": 5,
    "browser_cards": 100,
    "browser_model_iterations": 3,
    "browser_render_iterations": 3,
}

# These are engineering regression budgets for the dataset above on a supported
# developer workstation. They are not production SLOs and do not claim usable
# internet-scale sync, pedagogy, community acceptance, or end-user experience.
BUDGETS = {
    "startup.fresh_process_external.p95_ms": 500.0,
    "startup.existing_state_process_external.p95_ms": 500.0,
    "startup.warm_cards_read.p95_ms": 10.0,
    "startup.warm_readiness.p95_ms": 50.0,
    "catalog.synthetic_process_external.p95_ms": 2000.0,
    "catalog.synthetic_cards_read.p95_ms": 25.0,
    "history.append.p95_ms": 15.0,
    "history.append_total_ms": 60000.0,
    "history.rebuild_ms": 2000.0,
    "history.verify_ms": 2000.0,
    "history.storage_bytes": 64 * 1024 * 1024,
    "peer_snapshots.store.p95_ms": 100.0,
    "peer_snapshots.store_total_ms": 10000.0,
    "peer_snapshots.list_ms": 500.0,
    "peer_snapshots.get_ms": 100.0,
    "peer_snapshots.verify_ms": 100.0,
    "peer_snapshots.storage_bytes": 32 * 1024 * 1024,
    "browser.model.p95_ms": 200.0,
    "browser.render.p95_ms": 100.0,
    "browser.chrome.render.p95_ms": 500.0,
    "browser.chrome.layout_probe.forced_layout_ms": 250.0,
}


def _elapsed_ms(started: float) -> float:
    return (time.perf_counter() - started) * 1000.0


def _percentile(values: Sequence[float], ratio: float) -> float:
    if not values:
        raise ValueError("percentile requires values")
    ordered = sorted(values)
    return ordered[max(0, math.ceil(len(ordered) * ratio) - 1)]


def _summary(values: Sequence[float]) -> Dict[str, Any]:
    return {
        "sample_count": len(values),
        "minimum_ms": round(min(values), 6),
        "p50_ms": round(_percentile(values, 0.5), 6),
        "p95_ms": round(_percentile(values, 0.95), 6),
        "maximum_ms": round(max(values), 6),
    }


def _command_output(arguments: Sequence[str], fallback: str = "unavailable") -> str:
    try:
        result = subprocess.run(
            list(arguments),
            cwd=ROOT,
            check=True,
            capture_output=True,
            text=True,
            timeout=10,
        )
    except (OSError, subprocess.SubprocessError):
        return fallback
    return result.stdout.strip() or fallback


def _directory_measurement(root: Path) -> Dict[str, Any]:
    rows = []
    for path in sorted(root.rglob("*"), key=lambda item: str(item)):
        try:
            details = path.lstat()
        except FileNotFoundError:
            continue
        if stat.S_ISREG(details.st_mode) and not stat.S_ISLNK(details.st_mode):
            rows.append(
                {
                    "path": str(path.relative_to(root)),
                    "bytes": details.st_size,
                }
            )
    return {
        "regular_file_count": len(rows),
        "bytes": sum(row["bytes"] for row in rows),
        "largest_files": sorted(
            rows, key=lambda row: (-row["bytes"], row["path"])
        )[:8],
    }


STARTUP_PROBE = r"""
import json
import os
import time
from hapa_language.service import HapaLanguageService
started = time.perf_counter()
service = HapaLanguageService(
    data_root=os.environ["HAPA_PERF_DATA_ROOT"],
    state_root=os.environ["HAPA_PERF_STATE_ROOT"],
)
elapsed = (time.perf_counter() - started) * 1000.0
print(json.dumps({"internal_ms": elapsed, "card_count": service.cards()["count"]}))
"""


def _startup_probe(data_root: Path, state_root: Path) -> Dict[str, Any]:
    environment = dict(os.environ)
    environment["PYTHONPATH"] = str(ROOT) + os.pathsep + environment.get(
        "PYTHONPATH", ""
    )
    environment["HAPA_PERF_DATA_ROOT"] = str(data_root)
    environment["HAPA_PERF_STATE_ROOT"] = str(state_root)
    started = time.perf_counter()
    result = subprocess.run(
        [sys.executable, "-c", STARTUP_PROBE],
        cwd=ROOT,
        env=environment,
        capture_output=True,
        text=True,
        check=False,
        timeout=30,
    )
    external_ms = _elapsed_ms(started)
    if result.returncode != 0:
        raise RuntimeError("startup probe failed: " + result.stderr.strip())
    payload = json.loads(result.stdout)
    return {
        "external_ms": external_ms,
        "internal_ms": float(payload["internal_ms"]),
        "card_count": int(payload["card_count"]),
    }


def benchmark_startup(root: Path, dataset: Mapping[str, int]) -> Dict[str, Any]:
    data_root = ROOT / "data"
    repetitions = dataset["startup_repetitions"]
    fresh = [
        _startup_probe(data_root, root / ("fresh-%02d" % index))
        for index in range(repetitions)
    ]
    existing_root = root / "existing"
    _startup_probe(data_root, existing_root)
    existing = [
        _startup_probe(data_root, existing_root) for _index in range(repetitions)
    ]

    service = HapaLanguageService(
        data_root=data_root, state_root=root / "warm-in-process"
    )
    cards_times: List[float] = []
    readiness_times: List[float] = []
    for _index in range(dataset["warm_read_repetitions"] + 1):
        started = time.perf_counter()
        cards = service.cards()
        cards_elapsed = _elapsed_ms(started)
        started = time.perf_counter()
        readiness = service.readiness()
        readiness_elapsed = _elapsed_ms(started)
        if _index:
            cards_times.append(cards_elapsed)
            readiness_times.append(readiness_elapsed)
    return {
        "dataset": {
            "committed_card_count": cards["count"],
            "fresh_process_repetitions": repetitions,
            "existing_state_process_repetitions": repetitions,
            "warm_read_repetitions": dataset["warm_read_repetitions"],
        },
        "external_probe_label": (
            "one_shot_python_process_import_service_init_cards_read_json_output_and_exit_wall"
        ),
        "external_probe_boundary": (
            "wall time starts before Python process creation and ends after process "
            "exit; it includes interpreter startup, imports, HapaLanguageService "
            "construction, one cards() read, JSON output, and interpreter teardown; "
            "it is not time-to-listening, time-to-ready, or an interactive launch marker"
        ),
        "internal_probe_label": "HapaLanguageService_construction_only",
        "fresh_process_external": _summary(
            [row["external_ms"] for row in fresh]
        ),
        "fresh_process_internal": _summary(
            [row["internal_ms"] for row in fresh]
        ),
        "existing_state_process_external": _summary(
            [row["external_ms"] for row in existing]
        ),
        "existing_state_process_internal": _summary(
            [row["internal_ms"] for row in existing]
        ),
        "warm_cards_read": _summary(cards_times),
        "warm_readiness": _summary(readiness_times),
        "readiness_ok": bool(readiness["ok"]),
        "cold_warm_boundary": (
            "fresh/existing measurements use separate Python interpreters; fresh "
            "uses a new state root, existing reopens one state root; operating-system "
            "filesystem caches are uncontrolled; warm reads reuse one service instance"
        ),
    }


def benchmark_catalog(root: Path, dataset: Mapping[str, int]) -> Dict[str, Any]:
    data_root = root / "synthetic-data"
    fixture = build_synthetic_catalog(
        ROOT / "data", data_root, card_count=dataset["catalog_cards"]
    )
    fixture_size = _directory_measurement(data_root)
    probes = [
        _startup_probe(data_root, root / ("state-%02d" % index))
        for index in range(dataset["catalog_repetitions"])
    ]
    service = HapaLanguageService(
        data_root=data_root, state_root=root / "warm-state"
    )
    read_times = []
    for _index in range(11):
        started = time.perf_counter()
        cards = service.cards()
        elapsed = _elapsed_ms(started)
        if _index:
            read_times.append(elapsed)
    return {
        "dataset": fixture,
        "fixture_storage": fixture_size,
        "synthetic_process_external": _summary(
            [row["external_ms"] for row in probes]
        ),
        "synthetic_process_internal": _summary(
            [row["internal_ms"] for row in probes]
        ),
        "synthetic_cards_read": _summary(read_times),
        "loaded_card_count": cards["count"],
        "boundary": (
            "identity-rewritten clones of the ten committed candidate shapes; no "
            "new linguistic evidence, review, media, pedagogy, or production traffic"
        ),
    }


def benchmark_history(root: Path, dataset: Mapping[str, int]) -> Dict[str, Any]:
    storage = Storage(root)
    events = list(
        synthetic_private_events(
            dataset["history_events"],
            projection_state_bytes=dataset["history_projection_state_bytes"],
        )
    )
    append_times = []
    append_started = time.perf_counter()
    for event in events:
        started = time.perf_counter()
        receipt = storage.append_event("private", event, raise_on_quarantine=True)
        append_times.append(_elapsed_ms(started))
        if not receipt.accepted or receipt.idempotent:
            raise RuntimeError("performance event append was not a first acceptance")
    append_total_ms = _elapsed_ms(append_started)
    digest_before = storage.projection_digest("private")

    started = time.perf_counter()
    rebuild = storage.rebuild_projections("private")
    rebuild_ms = _elapsed_ms(started)
    started = time.perf_counter()
    verification = storage.verify_chains("private")
    verify_ms = _elapsed_ms(started)
    digest_after = storage.projection_digest("private")
    size = _directory_measurement(root)
    return {
        "dataset": {
            "event_count": len(events),
            "projection_count": rebuild.projection_count,
            "feed_count": 1,
            "projection_state_bytes": dataset["history_projection_state_bytes"],
            "fixture_digest": event_fixture_digest(
                dataset["history_events"],
                projection_state_bytes=dataset["history_projection_state_bytes"],
            ),
            "privacy_class": "local_private",
            "export_class": "never",
        },
        "append": _summary(append_times),
        "append_total_ms": round(append_total_ms, 6),
        "rebuild_ms": round(rebuild_ms, 6),
        "verify_ms": round(verify_ms, 6),
        "verification_ok": bool(verification["ok"]),
        "events_checked": verification["events_checked"],
        "projection_digest_stable": digest_before == digest_after,
        "projection_digest": digest_after,
        "storage_bytes": size["bytes"],
        "storage": size,
        "boundary": (
            "single synthetic private feed with one distinct projection per event; "
            "append timing excludes fixture construction and includes the storage "
            "layer's per-event validation, transaction, projection, and connection"
        ),
    }


def benchmark_peer_snapshots(root: Path, dataset: Mapping[str, int]) -> Dict[str, Any]:
    root.mkdir(parents=True, exist_ok=True)
    store = PeerSnapshotStore(root)
    store_times = []
    last_digest = ""
    started_all = time.perf_counter()
    for version in range(1, dataset["peer_snapshots"] + 1):
        snapshot = synthetic_peer_snapshot(
            version, object_count=dataset["peer_objects_per_snapshot"]
        )
        started = time.perf_counter()
        receipt = store.store_snapshot(
            snapshot,
            idempotency_key="performance-store-%04d" % version,
            expected_replica_version=version - 1,
        )
        store_times.append(_elapsed_ms(started))
        last_digest = str(receipt["snapshot_digest"])
    store_total_ms = _elapsed_ms(started_all)

    started = time.perf_counter()
    snapshots = store.list_snapshots(replica_id="replica:performance")
    list_ms = _elapsed_ms(started)
    started = time.perf_counter()
    detail = store.get_snapshot(last_digest)
    get_ms = _elapsed_ms(started)
    started = time.perf_counter()
    verified = store.verify(
        "replica:performance",
        last_digest,
        expected_replica_version=dataset["peer_snapshots"],
        idempotency_key="performance-verify-latest",
    )
    verify_ms = _elapsed_ms(started)
    size = _directory_measurement(root / "peer-snapshots")
    return {
        "dataset": {
            "snapshot_count": dataset["peer_snapshots"],
            "objects_per_snapshot": dataset["peer_objects_per_snapshot"],
            "object_instances": dataset["peer_snapshots"]
            * dataset["peer_objects_per_snapshot"],
            "latest_fixture_digest": peer_fixture_digest(
                dataset["peer_snapshots"],
                object_count=dataset["peer_objects_per_snapshot"],
            ),
            "custody_verification": "verified_fixture",
            "media": "none",
        },
        "store": _summary(store_times),
        "store_total_ms": round(store_total_ms, 6),
        "list_ms": round(list_ms, 6),
        "get_ms": round(get_ms, 6),
        "verify_ms": round(verify_ms, 6),
        "listed_snapshot_count": len(snapshots),
        "latest_status": detail["analysis"]["status"],
        "verify_operation": verified["operation"],
        "storage_bytes": size["bytes"],
        "storage": size,
        "boundary": (
            "isolated local peer-snapshot cache with deterministic ready snapshots; "
            "no network, discovery, remote peer, transfer interruption, media payload, "
            "or public-feed append is measured"
        ),
    }


def benchmark_browser(dataset: Mapping[str, int]) -> Dict[str, Any]:
    result = subprocess.run(
        [
            "node",
            str(ROOT / "benchmarks" / "browser_benchmark.mjs"),
            "--cards",
            str(dataset["browser_cards"]),
            "--model-iterations",
            str(dataset["browser_model_iterations"]),
            "--render-iterations",
            str(dataset["browser_render_iterations"]),
        ],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=False,
        timeout=60,
    )
    if result.returncode != 0:
        raise RuntimeError("browser benchmark failed: " + result.stderr.strip())
    return json.loads(result.stdout)


def _max_rss_bytes(usage: resource.struct_rusage) -> int:
    # macOS reports bytes; Linux and most BSD Python builds report KiB.
    value = int(usage.ru_maxrss)
    return value if platform.system() == "Darwin" else value * 1024


def measured_input_manifest(root: Path = ROOT) -> Dict[str, Any]:
    """Hash the closed product-input tree consumed by the benchmark lanes."""

    root = Path(root).resolve()
    selected: set[str] = set()

    def add_tree(relative_root: str, *, python_only: bool = False) -> None:
        directory = root / relative_root
        if not directory.is_dir() or directory.is_symlink():
            raise RuntimeError("measured input root is unavailable: " + relative_root)
        for path in sorted(directory.rglob("*"), key=lambda value: value.as_posix()):
            relative = path.relative_to(root).as_posix()
            if path.is_symlink():
                raise RuntimeError("measured input tree contains a symlink: " + relative)
            if not path.is_file():
                continue
            if "__pycache__" in path.parts or path.suffix == ".pyc":
                continue
            if python_only and path.suffix != ".py":
                continue
            selected.add(relative)

    add_tree("benchmarks")
    add_tree("hapa_language", python_only=True)
    add_tree("schemas")
    add_tree("data")
    for relative in ("web/index.html", "web/styles.css", "web/app.js"):
        path = root / relative
        if not path.is_file() or path.is_symlink():
            raise RuntimeError("measured web input is unavailable: " + relative)
        selected.add(relative)

    entries = []
    for relative in sorted(selected):
        payload = (root / relative).read_bytes()
        entries.append(
            {
                "path": relative,
                "bytes": len(payload),
                "sha256": hashlib.sha256(payload).hexdigest(),
            }
        )
    selection = {
        "benchmarks": "all regular files excluding __pycache__ and .pyc",
        "hapa_language": "all recursive .py regular files",
        "schemas": "all regular files",
        "data": "all regular files",
        "web": ["web/index.html", "web/styles.css", "web/app.js"],
        "symlinks": "rejected",
    }
    tree_payload = {
        "schema_version": INPUT_MANIFEST_SCHEMA,
        "selection": selection,
        "entries": entries,
    }
    tree_digest = hashlib.sha256(
        json.dumps(
            tree_payload,
            ensure_ascii=False,
            allow_nan=False,
            separators=(",", ":"),
            sort_keys=True,
        ).encode("utf-8")
    ).hexdigest()
    return {
        **tree_payload,
        "entry_count": len(entries),
        "total_bytes": sum(entry["bytes"] for entry in entries),
        "tree_digest": tree_digest,
    }


def _environment(input_manifest: Mapping[str, Any]) -> Dict[str, Any]:
    status = _command_output(["git", "status", "--short"], fallback="")
    return {
        "platform": platform.platform(),
        "machine": platform.machine(),
        "processor": platform.processor() or "unreported",
        "macos": _command_output(["sw_vers", "-productVersion"]),
        "python": platform.python_version(),
        "python_executable": sys.executable,
        "node": _command_output(["node", "--version"]),
        "git_commit": _command_output(["git", "rev-parse", "HEAD"]),
        "git_worktree_clean": not bool(status),
        "measured_input_entry_count": input_manifest["entry_count"],
        "measured_input_total_bytes": input_manifest["total_bytes"],
        "measured_input_tree_digest": input_manifest["tree_digest"],
    }


def _lookup(report: Mapping[str, Any], dotted: str) -> Any:
    value: Any = report["results"]
    for component in dotted.split("."):
        value = value[component]
    return value


def _checks(report: Mapping[str, Any]) -> List[Dict[str, Any]]:
    checks = []
    for metric, maximum in BUDGETS.items():
        actual = float(_lookup(report, metric))
        checks.append(
            {
                "metric": metric,
                "comparison": "less_than_or_equal",
                "maximum": maximum,
                "actual": actual,
                "ok": actual <= maximum,
            }
        )
    invariant_checks = {
        "startup.readiness_ok": report["results"]["startup"]["readiness_ok"],
        "catalog.loaded_count_matches": (
            report["results"]["catalog"]["loaded_card_count"]
            == report["results"]["catalog"]["dataset"]["card_count"]
        ),
        "history.verification_ok": report["results"]["history"][
            "verification_ok"
        ],
        "history.projection_digest_stable": report["results"]["history"][
            "projection_digest_stable"
        ],
        "peer_snapshots.count_matches": (
            report["results"]["peer_snapshots"]["listed_snapshot_count"]
            == report["results"]["peer_snapshots"]["dataset"]["snapshot_count"]
        ),
        "peer_snapshots.latest_ready": (
            report["results"]["peer_snapshots"]["latest_status"] == "ready"
        ),
        "browser.contract_ok": report["results"]["browser"]["ok"],
        "browser.model_ordering": report["results"]["browser"]["model"][
            "ordering_correct"
        ],
        "browser.render_ordering": report["results"]["browser"]["render"][
            "ordering_correct"
        ],
        "browser.chrome_measured": (
            report["results"]["browser"]["chrome"]["status"] == "measured"
        ),
        "browser.chrome_geometry_nonzero": (
            report["results"]["browser"]["chrome"]["layout_probe"][
                "grid_width_css_px"
            ]
            > 0
            and report["results"]["browser"]["chrome"]["layout_probe"][
                "grid_height_css_px"
            ]
            > 0
        ),
    }
    checks.extend(
        {
            "metric": metric,
            "comparison": "is_true",
            "actual": bool(actual),
            "ok": bool(actual),
        }
        for metric, actual in invariant_checks.items()
    )
    if report["profile"] == "default":
        default_identities = {
            "catalog.default_fixture_identity": report["results"]["catalog"][
                "dataset"
            ]["content_digest"],
            "history.default_fixture_identity": report["results"]["history"][
                "dataset"
            ]["fixture_digest"],
            "peer_snapshots.default_fixture_identity": report["results"]
            ["peer_snapshots"]["dataset"]["latest_fixture_digest"],
        }
        expected = {
            "catalog.default_fixture_identity": DEFAULT_FIXTURE_IDENTITIES[
                "catalog_99"
            ],
            "history.default_fixture_identity": DEFAULT_FIXTURE_IDENTITIES[
                "private_events_5000_state_512"
            ],
            "peer_snapshots.default_fixture_identity": DEFAULT_FIXTURE_IDENTITIES[
                "peer_snapshot_100_objects_25"
            ],
        }
        checks.extend(
            {
                "metric": metric,
                "comparison": "equals_pinned_digest",
                "expected": expected[metric],
                "actual": actual,
                "ok": actual == expected[metric],
            }
            for metric, actual in default_identities.items()
        )
    return checks


def run(profile: str) -> Dict[str, Any]:
    dataset = dict(DEFAULT_DATASET if profile == "default" else QUICK_DATASET)
    input_manifest = measured_input_manifest()
    environment = _environment(input_manifest)
    recorded_at = datetime.now(timezone.utc).isoformat(timespec="seconds").replace(
        "+00:00", "Z"
    )
    started = time.perf_counter()
    with tempfile.TemporaryDirectory(prefix="hapa-language-performance-") as temporary:
        root = Path(temporary)
        results: Dict[str, Any] = {}
        step_durations: Dict[str, float] = {}
        steps = (
            ("startup", lambda: benchmark_startup(root / "startup", dataset)),
            ("catalog", lambda: benchmark_catalog(root / "catalog", dataset)),
            ("history", lambda: benchmark_history(root / "history", dataset)),
            (
                "peer_snapshots",
                lambda: benchmark_peer_snapshots(root / "peer", dataset),
            ),
            ("browser", lambda: benchmark_browser(dataset)),
        )
        for name, operation in steps:
            step_started = time.perf_counter()
            results[name] = operation()
            step_durations[name] = _elapsed_ms(step_started) / 1000.0
    report: Dict[str, Any] = {
        "schema_version": REPORT_SCHEMA,
        "run_id": "hapa-language-performance-%s-%s-%s"
        % (
            environment["git_commit"][:8],
            environment["measured_input_tree_digest"][:12],
            profile,
        ),
        "recorded_at": recorded_at,
        "profile": profile,
        "truth_status": "synthetic_prototype_engineering_measurement",
        "claim_boundary": {
            "production_scale_claim": False,
            "capacity_plan": False,
            "user_experience_study": False,
            "pedagogical_evidence": False,
            "community_validation": False,
            "internet_peer_measurement": False,
            "statement": (
                "Budgets guard Prototype 0.1 regressions on one developer workstation; "
                "they do not establish a production SLO or product-scale capacity."
            ),
        },
        "environment": environment,
        "input_manifest": input_manifest,
        "dataset": dataset,
        "budgets": dict(BUDGETS),
        "results": results,
        "duration_ms": round(_elapsed_ms(started), 6),
    }
    report["checks"] = _checks(report)
    report["ok"] = all(check["ok"] for check in report["checks"])
    report["duration_seconds"] = round(report["duration_ms"] / 1000.0, 6)
    report["steps_results"] = []
    for name in ("startup", "catalog", "history", "peer_snapshots", "browser"):
        relevant = [
            check
            for check in report["checks"]
            if check["metric"].startswith(name + ".")
        ]
        report["steps_results"].append(
            {
                "name": name,
                "ok": all(check["ok"] for check in relevant),
                "duration_seconds": round(step_durations[name], 6),
                "error": None,
                "data": {
                    "dataset": results[name].get("dataset"),
                    "checks": len(relevant),
                },
            }
        )
    report["tasks"] = []
    report["downloads"] = []
    report["errors"] = []
    report["artifacts"] = [
        {
            "kind": "ephemeral_synthetic_measurement",
            "retained": False,
            "reason": "temporary state and generated catalog are removed after measurement",
        }
    ]
    report["provenance"] = {
        "repository": str(ROOT),
        "git_commit": environment["git_commit"],
        "git_worktree_clean": environment["git_worktree_clean"],
        "measured_input_entry_count": input_manifest["entry_count"],
        "measured_input_total_bytes": input_manifest["total_bytes"],
        "measured_input_tree_digest": input_manifest["tree_digest"],
        "measured_input_manifest": "report.input_manifest",
        "command": "python3 benchmarks/run_performance.py --profile %s" % profile,
        "fixture_module": "benchmarks/fixtures.py",
        "browser_probe": "benchmarks/browser_benchmark.mjs",
    }
    self_usage = resource.getrusage(resource.RUSAGE_SELF)
    child_usage = resource.getrusage(resource.RUSAGE_CHILDREN)
    report["resources"] = {
        "runner_max_rss_bytes": _max_rss_bytes(self_usage),
        "child_process_max_rss_bytes": _max_rss_bytes(child_usage),
        "runner_user_cpu_seconds": round(self_usage.ru_utime, 6),
        "runner_system_cpu_seconds": round(self_usage.ru_stime, 6),
        "child_user_cpu_seconds": round(child_usage.ru_utime, 6),
        "child_system_cpu_seconds": round(child_usage.ru_stime, 6),
        "rss_boundary": (
            "process high-water marks, not steady-state resident memory; child value "
            "is the operating-system aggregate reported for completed probes"
        ),
    }
    return report


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--profile", choices=("default", "quick"), default="default"
    )
    parser.add_argument(
        "--pretty", action="store_true", help="pretty-print the JSON report"
    )
    arguments = parser.parse_args(argv)
    try:
        report = run(arguments.profile)
    except Exception as exc:
        commit = _command_output(["git", "rev-parse", "HEAD"])
        report = {
            "schema_version": REPORT_SCHEMA,
            "run_id": "hapa-language-performance-%s-%s"
            % (commit[:12], arguments.profile),
            "recorded_at": datetime.now(timezone.utc)
            .isoformat(timespec="seconds")
            .replace("+00:00", "Z"),
            "profile": arguments.profile,
            "ok": False,
            "truth_status": "performance_probe_failed_no_capacity_inferred",
            "steps_results": [],
            "tasks": [],
            "downloads": [],
            "artifacts": [],
            "errors": [
                {
                    "code": "performance_probe_failed",
                    "type": exc.__class__.__name__,
                    "message": str(exc),
                }
            ],
            "error": {
                "code": "performance_probe_failed",
                "type": exc.__class__.__name__,
                "message": str(exc),
            },
            "provenance": {
                "repository": str(ROOT),
                "git_commit": commit,
                "command": "python3 benchmarks/run_performance.py --profile %s"
                % arguments.profile,
            },
        }
    print(
        json.dumps(
            report,
            ensure_ascii=False,
            allow_nan=False,
            indent=2 if arguments.pretty else None,
            separators=None if arguments.pretty else (",", ":"),
            sort_keys=True,
        )
    )
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
