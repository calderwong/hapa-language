import gzip
import hashlib
import io
import json
import os
import shutil
import socket
import sqlite3
import tempfile
import unittest
from collections import namedtuple
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

from hapa_language.capacity_reservations import CapacityReservationError
from hapa_language.events import canonical_json
from hapa_language.wikidict_current_refresh import (
    ACQUISITION_RECEIPT_SCHEMA,
    CAPACITY_RECEIPT_TTL_SECONDS,
    CAPACITY_SCHEMA,
    AcquisitionSpec,
    CurrentDumpAcquirer,
    CurrentRefreshBuilder,
    CurrentRefreshError,
    CurrentSnapshotQuery,
    FORBIDDEN_INFERENCES,
    LANGUAGES,
    MANIFEST_COMPRESSED_BYTES,
    MANIFEST_RECORDS,
    RELATION,
    ResumableArtifactVault,
    SELECTED_MANIFEST_SHA256,
    SNAPSHOT_DATE,
    StrictHTTPSTransport,
    TABLES,
    WIKIMEDIA_USER_AGENT,
    _iter_page_rows,
    _important_usage_capacity,
    _derive_aliases_and_edges,
    _derive_snapshot,
    _register_sha256,
    _require_sqlite_temp_on_stage_volume,
    _receipt_digest,
    _sqlite_schema,
    capacity_preflight,
    capacity_receipt_is_live,
    iter_sql_tuples,
    load_refresh_decision,
    locked_manifest,
    snapshot_directory,
)


ROOT = Path(__file__).resolve().parents[1]
DECISION = ROOT / "docs" / "adr" / "wikidict-refresh-decision.v1.json"


def mysql_bytes(value):
    escaped = (
        value.replace(b"\\", b"\\\\")
        .replace(b"\x00", b"\\0")
        .replace(b"\n", b"\\n")
        .replace(b"\r", b"\\r")
        .replace(b"\t", b"\\t")
        .replace(b"'", b"\\'")
    )
    return b"'" + escaped + b"'"


def sql_file(table, columns, rows):
    definitions = []
    for column in columns:
        kind = "int" if column in {
            "page_id",
            "page_namespace",
            "page_is_redirect",
            "pp_page",
            "rd_from",
            "rd_namespace",
        } else "varbinary(255)"
        definitions.append(("  `%s` %s NOT NULL" % (column, kind)).encode("ascii"))
    tuples = []
    for row in rows:
        fields = []
        for value in row:
            if value is None:
                fields.append(b"NULL")
            elif isinstance(value, int):
                fields.append(str(value).encode("ascii"))
            else:
                fields.append(mysql_bytes(value))
        tuples.append(b"(" + b",".join(fields) + b")")
    return (
        b"-- synthetic, not live Wikimedia data\nCREATE TABLE `"
        + table.encode("ascii")
        + b"` (\n"
        + b",\n".join(definitions)
        + b"\n) ENGINE=InnoDB;\nINSERT INTO `"
        + table.encode("ascii")
        + b"` VALUES "
        + b",".join(tuples)
        + b";\n"
    )


TITLES = {
    "en": b"Cafe\xcc\x81_topic",  # NFD is intentionally preserved.
    "it": "Caffè_topic".encode("utf-8"),
    "ja": "珈琲_topic".encode("utf-8"),
    "zh": "咖啡_topic".encode("utf-8"),
    "vi": "Cà_phê_topic".encode("utf-8"),
    "ko": "커피_topic".encode("utf-8"),
}


def fixture_sql(language, table, reverse=False):
    base = (LANGUAGES.index(language) + 1) * 100
    canonical = base + 1
    alias = base + 2
    nonmain = base + 3
    noqid = base + 4
    malformed = base + 5
    conflict = base + 6
    duplicate_a = base + 7
    duplicate_b = base + 8
    broken = base + 9
    cross_ns = base + 10
    cycle_a = base + 11
    cycle_b = base + 12
    if table == "page":
        columns = ("page_title", "page_is_redirect", "page_id", "page_namespace")
        rows = [
            (TITLES[language], 0, canonical, 0),
            (b"Alias_" + language.encode("ascii"), 1, alias, 0),
            (b"Talk_" + language.encode("ascii"), 0, nonmain, 1),
            (b"No_QID_" + language.encode("ascii"), 0, noqid, 0),
            (b"Malformed_" + language.encode("ascii"), 0, malformed, 0),
            (b"Conflict_" + language.encode("ascii"), 0, conflict, 0),
            (b"Duplicate_A_" + language.encode("ascii"), 0, duplicate_a, 0),
            (b"Duplicate_B_" + language.encode("ascii"), 0, duplicate_b, 0),
            (b"Broken_" + language.encode("ascii"), 1, broken, 0),
            (b"Cross_NS_" + language.encode("ascii"), 1, cross_ns, 0),
            (b"Cycle_A_" + language.encode("ascii"), 1, cycle_a, 0),
            (b"Cycle_B_" + language.encode("ascii"), 1, cycle_b, 0),
        ]
    elif table == "page_props":
        columns = ("pp_value", "pp_page", "pp_propname", "pp_sortkey")
        rows = [
            (b"Q100", canonical, b"wikibase_item", None),
            (b"Q100", nonmain, b"wikibase_item", None),
            (b"q100", malformed, b"wikibase_item", None),
            (b"Q300", conflict, b"wikibase_item", None),
            (b"Q301", conflict, b"wikibase_item", None),
            (b"Q200", duplicate_a, b"wikibase_item", None),
            (b"Q200", duplicate_b, b"wikibase_item", None),
            (b"ignored", canonical, b"displaytitle", None),
        ]
    else:
        columns = ("rd_title", "rd_from", "rd_fragment", "rd_namespace", "rd_interwiki")
        rows = [
            (TITLES[language], alias, b"", 0, b""),
            (b"Missing_target", broken, b"", 0, b""),
            (b"Talk_" + language.encode("ascii"), cross_ns, b"", 1, b""),
            (b"Cycle_B_" + language.encode("ascii"), cycle_a, b"", 0, b""),
            (b"Cycle_A_" + language.encode("ascii"), cycle_b, b"", 0, b""),
        ]
    if reverse:
        rows = list(reversed(rows))
    return sql_file(table, columns, rows)


class FixtureResponse(io.BytesIO):
    def __init__(
        self,
        value,
        url,
        offset,
        expected_total,
        *,
        final_url=None,
        status=None,
        content_range=None,
        content_encoding=None,
    ):
        super().__init__(value[offset:])
        self.url = final_url or url
        self.status = status if status is not None else (206 if offset else 200)
        self.headers = {"Content-Length": str(expected_total - offset)}
        if offset:
            self.headers["Content-Range"] = (
                content_range
                if content_range is not None
                else "bytes %d-%d/%d" % (offset, expected_total - 1, expected_total)
            )
        if content_encoding is not None:
            self.headers["Content-Encoding"] = content_encoding


class FixtureTransport:
    def __init__(self, values, **response_options):
        self.values = values
        self.response_options = response_options
        self.calls = []

    def open(self, url, offset):
        self.calls.append((url, offset))
        value = self.values[url]
        return FixtureResponse(value, url, offset, len(value), **self.response_options)


def acquire_fixture(root, reverse=False):
    vault = ResumableArtifactVault(root, chunk_bytes=17)
    receipts = []
    objects = {}
    specs = []
    for language in LANGUAGES:
        for table in TABLES:
            payload = gzip.compress(fixture_sql(language, table, reverse=reverse), mtime=0)
            url = "fixture://%s/%s.sql.gz" % (language, table)
            spec = AcquisitionSpec(
                key="fixture-%s-%s" % (language, table),
                language=language,
                table=table,
                snapshot_date=SNAPSHOT_DATE,
                filename="%s-%s.sql.gz" % (language, table),
                source_url=url,
                expected_bytes=len(payload),
                expected_sha1=hashlib.sha1(payload).hexdigest(),
                expected_sha256=hashlib.sha256(payload).hexdigest(),
                synthetic=True,
            )
            specs.append(spec)
            objects[url] = payload
    transport = FixtureTransport(objects)
    for spec in specs:
        receipts.append(vault.acquire(spec, transport))
    return vault, receipts, transport


class ManifestAndCapacityTests(unittest.TestCase):
    def test_closed_manifest_is_exact_and_truthful_about_acquisition_debt(self):
        manifest = locked_manifest()
        self.assertEqual(manifest["record_count"], MANIFEST_RECORDS)
        self.assertEqual(manifest["compressed_bytes"], MANIFEST_COMPRESSED_BYTES)
        self.assertEqual(manifest["records_sha256"], SELECTED_MANIFEST_SHA256)
        self.assertEqual(len(manifest["artifacts"]), 18)
        self.assertEqual(len(manifest["dumpstatus_manifests"]), 6)
        self.assertEqual(manifest["truth_state"], "partial")
        self.assertIn("no_production_artifact_bytes", manifest["acquisition_truth"])
        self.assertTrue(all(row["local_sha256"] is None for row in manifest["artifacts"]))
        self.assertFalse(any("/latest/" in row["url"] for row in manifest["artifacts"]))

    def test_any_machine_lock_drift_fails_closed(self):
        original = json.loads(DECISION.read_text(encoding="utf-8"))
        mutations = []
        latest = json.loads(json.dumps(original))
        latest["selected_artifacts"][0]["url"] = latest["selected_artifacts"][0]["url"].replace(
            "/20260701/", "/latest/"
        )
        mutations.append(latest)
        policy = json.loads(json.dumps(original))
        policy["acquisition_policy"]["allow_latest_url"] = True
        mutations.append(policy)
        extra = json.loads(json.dumps(original))
        extra["truth_boundary"]["translation_equivalent"] = True
        mutations.append(extra)
        removed = json.loads(json.dumps(original))
        removed["selected_artifacts"].pop()
        mutations.append(removed)
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "decision.json"
            for mutation in mutations:
                path.write_text(json.dumps(mutation), encoding="utf-8")
                with self.assertRaises(CurrentRefreshError) as caught:
                    load_refresh_decision(path)
                self.assertEqual(caught.exception.code, "decision_lock_drift")

    def test_preflight_uses_live_measurements_and_types_capacity_block(self):
        Usage = namedtuple("Usage", "total used free")
        with tempfile.TemporaryDirectory() as temporary, mock.patch(
            "hapa_language.wikidict_current_refresh.shutil.disk_usage",
            return_value=Usage(300_000_000_000, 160_000_000_000, 140_000_000_000),
        ), mock.patch(
            "hapa_language.wikidict_current_refresh._physical_memory_bytes",
            return_value=16_000_000_000,
        ), mock.patch(
            "hapa_language.wikidict_current_refresh._current_rss_bytes",
            return_value=100_000_000,
        ), mock.patch(
            "hapa_language.wikidict_current_refresh.os.cpu_count", return_value=8
        ), mock.patch(
            "hapa_language.wikidict_current_refresh._important_usage_capacity",
            return_value=(
                None,
                {
                    "status": "provider_unavailable",
                    "provider": None,
                },
            ),
        ):
            report = capacity_preflight(Path(temporary) / "state")
            receipt_path = Path(report["receipt_path"])
            persisted = json.loads(receipt_path.read_text(encoding="utf-8"))
            receipt_exists = receipt_path.is_file()
        self.assertEqual(report["schema"], CAPACITY_SCHEMA)
        self.assertEqual(report["free_bytes"], 140_000_000_000)
        self.assertEqual(report["immediately_free_bytes"], 140_000_000_000)
        self.assertIsNone(report["important_usage_available_bytes"])
        self.assertIsNone(report["estimated_reclaimable_bytes"])
        self.assertEqual(report["build_peak_bytes"], 120_259_084_288)
        self.assertEqual(report["untouched_reserve_bytes"], 68_719_476_736)
        self.assertEqual(report["capacity_basis"], "immediately_free_conservative_fallback")
        self.assertNotEqual(report["free_bytes"], 221_661_609_984)
        self.assertFalse(report["ok"])
        self.assertTrue(report["capacity_blocked"])
        self.assertEqual(report["result"], "capacity_blocked")
        self.assertEqual(report["derived_start_gate_bytes"], 188_978_561_024)
        self.assertEqual(
            sum(report["peak_allocation_components"].values()), 188_978_561_024
        )
        self.assertEqual(report["truth_state"], "partial")
        self.assertTrue(receipt_exists)
        self.assertNotIn("receipt_path", persisted)
        self.assertEqual(persisted["receipt_digest"], report["receipt_digest"])
        self.assertTrue(capacity_receipt_is_live(report))
        expired_at = datetime.fromisoformat(report["expires_at"].replace("Z", "+00:00"))
        self.assertFalse(
            capacity_receipt_is_live(report, at=expired_at + timedelta(milliseconds=1))
        )

    def test_macos_important_usage_credit_keeps_immediate_reserve_and_receipts_append(self):
        Usage = namedtuple("Usage", "total used free")
        base = datetime.now(timezone.utc)

        def render(value):
            return value.isoformat(timespec="milliseconds").replace("+00:00", "Z")

        first_window = (
            render(base - timedelta(seconds=2)),
            render(base + timedelta(minutes=4, seconds=58)),
        )
        second_window = (
            render(base - timedelta(seconds=1)),
            render(base + timedelta(minutes=4, seconds=59)),
        )
        with tempfile.TemporaryDirectory() as temporary, mock.patch(
            "hapa_language.wikidict_current_refresh.shutil.disk_usage",
            return_value=Usage(8_000_000_000_000, 7_900_000_000_000, 100_000_000_000),
        ), mock.patch(
            "hapa_language.wikidict_current_refresh._important_usage_capacity",
            return_value=(
                250_000_000_000,
                {
                    "status": "measured",
                    "provider": "fixture",
                },
            ),
        ), mock.patch(
            "hapa_language.wikidict_current_refresh._physical_memory_bytes",
            return_value=16_000_000_000,
        ), mock.patch(
            "hapa_language.wikidict_current_refresh._current_rss_bytes",
            return_value=100_000_000,
        ), mock.patch(
            "hapa_language.wikidict_current_refresh.os.cpu_count", return_value=8
        ), mock.patch(
            "hapa_language.wikidict_current_refresh._capacity_window",
            side_effect=(first_window, second_window),
        ):
            state = Path(temporary) / "state"
            first = capacity_preflight(state)
            first_bytes = Path(first["receipt_path"]).read_bytes()
            second = capacity_preflight(state)
            receipt_paths = sorted(
                (state / "wikidict-current-refresh" / "capacity-receipts").glob(
                    "capacity-*.json"
                )
            )
            first_bytes_after = Path(first["receipt_path"]).read_bytes()
        self.assertTrue(first["ok"])
        self.assertTrue(second["ok"])
        self.assertEqual(first["receipt_freshness"], "live")
        self.assertEqual(second["receipt_freshness"], "live")
        self.assertEqual(first["capacity_basis"], "macos_important_usage_with_immediate_reserve")
        self.assertEqual(first["estimated_reclaimable_bytes"], 150_000_000_000)
        self.assertTrue(first["checks"]["immediately_free_space_preserves_untouched_reserve"])
        self.assertNotEqual(first["receipt_digest"], second["receipt_digest"])
        self.assertEqual(len(receipt_paths), 2)
        self.assertEqual(first_bytes_after, first_bytes)
        self.assertEqual(
            CAPACITY_RECEIPT_TTL_SECONDS,
            int(
                (
                    datetime.fromisoformat(first["expires_at"].replace("Z", "+00:00"))
                    - datetime.fromisoformat(first["measured_at"].replace("Z", "+00:00"))
                ).total_seconds()
            ),
        )

    def test_real_v2_capacity_audit_is_digest_bound_and_claim_limited(self):
        path = (
            ROOT
            / "docs"
            / "audits"
            / "2026-07-16-wikidict-current-capacity-v2.json"
        )
        receipt = json.loads(path.read_text(encoding="utf-8"))
        basis = {
            key: item for key, item in receipt.items() if key != "receipt_sha256"
        }
        self.assertEqual(
            receipt["receipt_sha256"],
            hashlib.sha256(canonical_json(basis).encode("utf-8")).hexdigest(),
        )
        capacity = receipt["capacity"]
        self.assertEqual(capacity["result"], "capacity_ready_for_attempt_only")
        self.assertIsNone(capacity["important_usage_available_bytes"])
        self.assertIsNone(capacity["estimated_reclaimable_bytes"])
        self.assertEqual(
            capacity["margin_bytes"],
            capacity["available_for_start_gate_bytes"]
            - capacity["required_start_gate_bytes"],
        )
        self.assertTrue(receipt["truth_boundary"]["phase_bound_recheck_required"])
        self.assertFalse(receipt["truth_boundary"]["current_snapshot_complete"])

    def test_non_macos_capacity_falls_back_without_inventing_reclaimable_bytes(self):
        with mock.patch("hapa_language.wikidict_current_refresh.sys.platform", "linux"):
            value, measurement = _important_usage_capacity(Path("/tmp"))
        self.assertIsNone(value)
        self.assertEqual(measurement["status"], "unsupported_platform")
        self.assertIsNone(measurement["provider"])

    def test_production_status_does_not_download_or_invent_sha256(self):
        with tempfile.TemporaryDirectory() as temporary, mock.patch.object(
            socket, "create_connection", side_effect=AssertionError("network forbidden")
        ):
            status = CurrentDumpAcquirer(Path(temporary) / "state").status()
        self.assertEqual(status["expected_records"], 24)
        self.assertEqual(status["verified_records"], 0)
        self.assertEqual(status["missing_records"], 24)
        self.assertFalse(status["production_artifacts_downloaded"])
        self.assertFalse(status["current_snapshot_complete"])
        self.assertFalse(status["production_current_coverage_claimed"])
        self.assertFalse(status["capacity_evaluated_by_status"])
        self.assertEqual(status["truth_state"], "partial")
        self.assertTrue(all(row["local_sha256"] is None for row in status["records"]))


class ResumableAcquisitionTests(unittest.TestCase):
    def test_capacity_adapter_preserves_nested_body_and_close_evidence(self):
        class NestedFailureLease:
            def __enter__(self):
                return self

            def close(self):
                raise AssertionError("context exit owns the synthetic close")

            def __exit__(self, exc_type, exc, traceback):
                combined = CapacityReservationError(
                    "capacity_reservation_close_failed_after_operation",
                    "fixture nested body and close failure",
                )
                combined.original_error_code = getattr(
                    exc, "code", type(exc).__name__
                )
                combined.cleanup_evidence = {
                    "status": "failed",
                    "cleanup_error": "capacity_ledger_write_failed",
                }
                raise combined from exc

        with tempfile.TemporaryDirectory() as temporary:
            builder = CurrentRefreshBuilder(Path(temporary) / "state")
            with mock.patch(
                "hapa_language.wikidict_current_refresh.capacity_preflight",
                return_value={"ok": True},
            ), mock.patch(
                "hapa_language.wikidict_current_refresh.CapacityReservationCoordinator"
            ) as coordinator_type, mock.patch.object(
                builder,
                "_build",
                side_effect=CurrentRefreshError(
                    "fixture_build_body_failed", "fixture build body failed"
                ),
            ):
                coordinator_type.return_value.acquire.return_value = (
                    NestedFailureLease()
                )
                with self.assertRaises(CurrentRefreshError) as failed:
                    builder.build([], synthetic_fixture=False)
        self.assertEqual(
            failed.exception.code,
            "capacity_reservation_close_failed_after_operation",
        )
        self.assertEqual(
            failed.exception.original_error_code, "fixture_build_body_failed"
        )
        self.assertEqual(
            failed.exception.cleanup_evidence,
            {
                "status": "failed",
                "cleanup_error": "capacity_ledger_write_failed",
            },
        )

    def test_https_transport_identifies_hapa_and_preserves_identity_encoding(self):
        url = "https://dumps.wikimedia.org/enwiki/20260701/dumpstatus.json"
        response = mock.Mock()
        response.geturl.return_value = url
        response.getcode.return_value = 206
        response.status = 206
        response.headers = {}
        transport = StrictHTTPSTransport(timeout_seconds=17)
        opener = mock.Mock()
        opener.open.return_value = response
        transport._opener = opener

        wrapped = transport.open(url, 9)
        try:
            request = opener.open.call_args.args[0]
            self.assertEqual(request.get_header("User-agent"), WIKIMEDIA_USER_AGENT)
            self.assertEqual(request.get_header("Accept-encoding"), "identity")
            self.assertEqual(request.get_header("Range"), "bytes=9-")
            self.assertEqual(opener.open.call_args.kwargs["timeout"], 17)
        finally:
            wrapped.close()

    def test_self_authored_receipt_cannot_replace_pinned_dumpstatus_bytes(self):
        with tempfile.TemporaryDirectory() as temporary:
            acquirer = CurrentDumpAcquirer(Path(temporary) / "state")
            spec = acquirer.dumpstatus_specs["ko"]
            forged_bytes = b"{}" + b" " * (spec.expected_bytes - 2)
            forged_sha256 = hashlib.sha256(forged_bytes).hexdigest()
            forged_sha1 = hashlib.sha1(forged_bytes).hexdigest()
            object_path = acquirer.vault.object_path(forged_sha256)
            object_path.parent.mkdir(mode=0o700, parents=True)
            object_path.write_bytes(forged_bytes)
            os.chmod(object_path, 0o600)
            forged = {
                "schema": ACQUISITION_RECEIPT_SCHEMA,
                "spec": spec.as_dict(),
                "expected_bytes": spec.expected_bytes,
                "observed_bytes": spec.expected_bytes,
                "official_sha1": None,
                "observed_sha1": forged_sha1,
                "pinned_source_sha256": spec.expected_sha256,
                "local_sha256": forged_sha256,
                "object_relpath": "objects/sha256/%s/%s"
                % (forged_sha256[:2], forged_sha256),
                "verified": True,
                "queryable": True,
                "truth_state": "current_staged",
                "license_provenance": {
                    "source_terms_url": "https://foundation.wikimedia.org/wiki/Policy:Terms_of_Use",
                    "current_snapshot_relabelled_cc0": False,
                    "redistribution_requires_separate_rights_gate": True,
                    "synthetic_fixture": False,
                },
                "claim_limit": "verified_source_bytes_not_import_backup_restore_activation_or_lexical_truth",
            }
            forged["receipt_digest"] = _receipt_digest(forged)
            acquirer.vault.receipt_path(spec).write_text(
                json.dumps(forged, sort_keys=True, separators=(",", ":")) + "\n",
                encoding="utf-8",
            )
            with self.assertRaises(CurrentRefreshError) as caught:
                acquirer.status()
        self.assertEqual(caught.exception.code, "receipt_integrity_failed")

    def make_spec(self, payload, expected_sha1=None):
        return AcquisitionSpec(
            key="fixture-en-page",
            language="en",
            table="page",
            snapshot_date=SNAPSHOT_DATE,
            filename="fixture-page.sql.gz",
            source_url="fixture://en/page.sql.gz",
            expected_bytes=len(payload),
            expected_sha1=expected_sha1 or hashlib.sha1(payload).hexdigest(),
            expected_sha256=hashlib.sha256(payload).hexdigest(),
            synthetic=True,
        )

    def test_interrupted_acquisition_resumes_and_publishes_only_verified_object(self):
        payload = b"0123456789" * 19
        spec = self.make_spec(payload)
        transport = FixtureTransport({spec.source_url: payload})
        with tempfile.TemporaryDirectory() as temporary:
            vault = ResumableArtifactVault(Path(temporary) / "state", chunk_bytes=7)
            partial = vault.acquire(spec, transport, byte_budget=31)
            self.assertEqual(partial["truth_state"], "partial")
            self.assertFalse(partial["queryable"])
            self.assertFalse(vault.object_path(hashlib.sha256(payload).hexdigest()).exists())
            receipt = vault.acquire(spec, transport)
            self.assertEqual(receipt["schema"], ACQUISITION_RECEIPT_SCHEMA)
            self.assertTrue(receipt["verified"])
            self.assertEqual(receipt["observed_bytes"], len(payload))
            self.assertEqual(receipt["official_sha1"], hashlib.sha1(payload).hexdigest())
            self.assertEqual(receipt["local_sha256"], hashlib.sha256(payload).hexdigest())
            self.assertEqual(transport.calls, [(spec.source_url, 0), (spec.source_url, 31)])
            self.assertEqual(oct(vault.object_path(receipt["local_sha256"]).stat().st_mode & 0o777), "0o600")
            self.assertEqual(vault.acquire(spec, transport), receipt)
            self.assertEqual(len(transport.calls), 2)

    def test_capacity_breach_is_chunk_cooperative_and_cannot_publish(self):
        payload = b"capacity-bounded-fixture" * 32
        spec = self.make_spec(payload)
        transport = FixtureTransport({spec.source_url: payload})
        with tempfile.TemporaryDirectory() as temporary:
            vault = ResumableArtifactVault(
                Path(temporary) / "state", chunk_bytes=11
            )
            calls = {"bounded": 0, "forced": 0}

            def progress(force):
                calls["forced" if force else "bounded"] += 1
                if force:
                    raise CurrentRefreshError(
                        "capacity_reserve_breached", "fixture capacity guard"
                    )

            with self.assertRaises(CurrentRefreshError) as blocked:
                vault.acquire(spec, transport, progress=progress)
            self.assertEqual(blocked.exception.code, "capacity_reserve_breached")
            self.assertGreater(calls["bounded"], 1)
            self.assertEqual(calls["forced"], 1)
            self.assertTrue(vault.partial_path(spec).is_file())
            # The forced post-read check fires before the returned chunk can
            # be written, so a heartbeat failure during read cannot allocate
            # one extra chunk behind the reserve guard.
            self.assertEqual(vault.partial_path(spec).stat().st_size, 0)
            self.assertFalse(vault.object_path(spec.expected_sha256).exists())
            self.assertFalse(vault.receipt_path(spec).exists())
            self.assertEqual(list(vault.quarantine.iterdir()), [])

            receipt = vault.acquire(spec, transport)
            self.assertTrue(receipt["verified"])
            self.assertTrue(vault.object_path(spec.expected_sha256).is_file())

    def test_capacity_close_failure_rolls_back_object_and_receipt_publication(self):
        payload = b"transactional-current-artifact" * 9
        spec = self.make_spec(payload)
        transport = FixtureTransport({spec.source_url: payload})
        with tempfile.TemporaryDirectory() as temporary:
            vault = ResumableArtifactVault(
                Path(temporary) / "state", chunk_bytes=13
            )

            def fail_close():
                raise CurrentRefreshError(
                    "capacity_ledger_write_failed", "fixture close failure"
                )

            with self.assertRaises(CurrentRefreshError) as failed:
                vault.acquire(
                    spec,
                    transport,
                    capacity_close=fail_close,
                )
            self.assertEqual(failed.exception.code, "capacity_ledger_write_failed")
            self.assertFalse(vault.object_path(spec.expected_sha256).exists())
            self.assertFalse(vault.receipt_path(spec).exists())
            self.assertEqual(vault.partial_path(spec).read_bytes(), payload)

            receipt = vault.acquire(spec, transport)
            self.assertTrue(receipt["verified"])
            self.assertFalse(vault.partial_path(spec).exists())

    def test_receipt_partial_write_or_fsync_failure_is_cleanly_retryable(self):
        from hapa_language import wikidict_current_refresh as refresh_module

        payload = b"transactional-exclusive-current-receipt" * 7
        spec = self.make_spec(payload)
        for mode in ("partial_write", "fsync"):
            with self.subTest(mode=mode), tempfile.TemporaryDirectory() as temporary:
                vault = ResumableArtifactVault(
                    Path(temporary) / "state", chunk_bytes=11
                )
                transport = FixtureTransport({spec.source_url: payload})
                if mode == "partial_write":
                    real_write_all = refresh_module._write_all

                    def partial_then_fail(descriptor, value):
                        if bytes(value).startswith(b"{"):
                            os.write(descriptor, bytes(value[:13]))
                            raise OSError("fixture torn receipt write")
                        return real_write_all(descriptor, value)

                    patcher = mock.patch(
                        "hapa_language.wikidict_current_refresh._write_all",
                        side_effect=partial_then_fail,
                    )
                else:
                    patcher = mock.patch(
                        "hapa_language.wikidict_current_refresh._fsync_receipt_file",
                        side_effect=OSError("fixture receipt fsync failure"),
                    )
                with patcher:
                    with self.assertRaises(OSError):
                        vault.acquire(spec, transport)
                receipt_path = vault.receipt_path(spec)
                self.assertFalse(receipt_path.exists())
                self.assertFalse(vault.object_path(spec.expected_sha256).exists())
                self.assertEqual(vault.partial_path(spec).read_bytes(), payload)
                self.assertEqual(
                    list(receipt_path.parent.glob(".receipt-stage-*")), []
                )

                receipt = vault.acquire(spec, transport)
                prior = receipt_path.read_bytes()
                self.assertTrue(receipt["verified"])
                with self.assertRaises(FileExistsError):
                    refresh_module._write_json_exclusive(receipt_path, receipt)
                self.assertEqual(receipt_path.read_bytes(), prior)
                self.assertEqual(vault.acquire(spec, transport), receipt)

    def test_receipt_reader_accepts_and_preserves_exact_crash_alias(self):
        from hapa_language import wikidict_current_refresh as refresh_module

        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            path = root / "receipt.json"
            value = {"schema": "fixture.current-receipt.v1", "value": 1}
            refresh_module._write_json_exclusive(path, value)
            alias = root / (".receipt-stage-" + "b" * 32)
            os.link(str(path), str(alias), follow_symlinks=False)

            self.assertEqual(
                refresh_module._read_json(
                    path, recover_publication_alias=True
                ),
                value,
            )
            self.assertEqual(path.stat().st_nlink, 2)
            self.assertEqual(alias.read_bytes(), path.read_bytes())

    def test_quarantine_publication_rolls_back_at_every_capacity_boundary(self):
        payload = b"current-quarantine-rollback"
        spec = self.make_spec(payload)
        for fail_at in (1, 2, 3):
            with self.subTest(fail_at=fail_at), tempfile.TemporaryDirectory() as temporary:
                vault = ResumableArtifactVault(
                    Path(temporary) / "state", chunk_bytes=7
                )
                partial = vault.partial_path(spec)
                partial.write_bytes(payload)
                calls = {"count": 0}

                def progress(force):
                    self.assertTrue(force)
                    calls["count"] += 1
                    if calls["count"] == fail_at:
                        raise CurrentRefreshError(
                            "capacity_reserve_breached", "fixture quarantine guard"
                        )

                with self.assertRaises(CurrentRefreshError) as blocked:
                    vault._quarantine_partial(
                        spec,
                        "fixture_quarantine_failure",
                        progress=progress,
                    )
                self.assertEqual(
                    blocked.exception.code, "capacity_reserve_breached"
                )
                self.assertEqual(partial.read_bytes(), payload)
                self.assertEqual(list(vault.quarantine.iterdir()), [])

    def test_rollback_cleanup_failure_preserves_original_and_typed_evidence(self):
        payload = b"rollback-evidence-current-artifact" * 5
        spec = self.make_spec(payload)
        transport = FixtureTransport({spec.source_url: payload})
        with tempfile.TemporaryDirectory() as temporary:
            vault = ResumableArtifactVault(
                Path(temporary) / "state", chunk_bytes=17
            )
            target = vault.object_path(spec.expected_sha256)
            partial = vault.partial_path(spec)
            real_replace = os.replace

            def fail_only_rollback(source, destination):
                if Path(source) == target and Path(destination) == partial:
                    raise OSError("fixture rollback cleanup failure")
                return real_replace(source, destination)

            def fail_close():
                raise CurrentRefreshError(
                    "capacity_ledger_write_failed", "fixture close failure"
                )

            with mock.patch(
                "hapa_language.wikidict_current_refresh.os.replace",
                side_effect=fail_only_rollback,
            ):
                with self.assertRaises(CurrentRefreshError) as failed:
                    vault.acquire(
                        spec,
                        transport,
                        capacity_close=fail_close,
                    )
            self.assertEqual(failed.exception.code, "publication_rollback_failed")
            self.assertEqual(
                failed.exception.original_error_code,
                "capacity_ledger_write_failed",
            )
            self.assertEqual(
                failed.exception.cleanup_evidence["status"], "failed"
            )

    def test_checksum_url_range_and_partial_tamper_fail_closed(self):
        payload = b"bounded fixture bytes"
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary) / "state"
            wrong_sha = self.make_spec(payload, expected_sha1="0" * 40)
            vault = ResumableArtifactVault(root, chunk_bytes=5)
            with self.assertRaises(CurrentRefreshError) as mismatch:
                vault.acquire(wrong_sha, FixtureTransport({wrong_sha.source_url: payload}))
            self.assertEqual(mismatch.exception.code, "official_sha1_mismatch")
            self.assertFalse(vault.object_path(hashlib.sha256(payload).hexdigest()).exists())

        with tempfile.TemporaryDirectory() as temporary:
            spec = self.make_spec(payload)
            vault = ResumableArtifactVault(Path(temporary) / "state", chunk_bytes=5)
            wrong_url = FixtureTransport(
                {spec.source_url: payload}, final_url="fixture://attacker/drift"
            )
            with self.assertRaises(CurrentRefreshError) as drift:
                vault.acquire(spec, wrong_url)
            self.assertEqual(drift.exception.code, "redirect_or_url_drift")

        with tempfile.TemporaryDirectory() as temporary:
            spec = self.make_spec(payload)
            vault = ResumableArtifactVault(Path(temporary) / "state", chunk_bytes=5)
            encoded = FixtureTransport(
                {spec.source_url: payload}, content_encoding="gzip"
            )
            with self.assertRaises(CurrentRefreshError) as encoding:
                vault.acquire(spec, encoded)
            self.assertEqual(encoding.exception.code, "content_encoding_invalid")

        with tempfile.TemporaryDirectory() as temporary:
            spec = self.make_spec(payload)
            vault = ResumableArtifactVault(Path(temporary) / "state", chunk_bytes=5)

            class TruncatedTransport:
                def open(self, url, offset):
                    return FixtureResponse(payload[:-3], url, offset, len(payload))

            with self.assertRaises(CurrentRefreshError) as truncated:
                vault.acquire(spec, TruncatedTransport())
            self.assertEqual(truncated.exception.code, "stream_truncated")
            self.assertTrue(vault.partial_path(spec).exists())
            self.assertEqual(list(vault.quarantine.iterdir()), [])

        with tempfile.TemporaryDirectory() as temporary:
            spec = self.make_spec(payload)
            vault = ResumableArtifactVault(Path(temporary) / "state", chunk_bytes=5)
            transport = FixtureTransport({spec.source_url: payload})
            vault.acquire(spec, transport, byte_budget=5)
            bad_range = FixtureTransport(
                {spec.source_url: payload}, content_range="bytes 0-1/2"
            )
            with self.assertRaises(CurrentRefreshError) as ranged:
                vault.acquire(spec, bad_range)
            self.assertEqual(ranged.exception.code, "resume_range_invalid")

        with tempfile.TemporaryDirectory() as temporary:
            spec = self.make_spec(payload)
            vault = ResumableArtifactVault(Path(temporary) / "state", chunk_bytes=5)
            transport = FixtureTransport({spec.source_url: payload})
            vault.acquire(spec, transport, byte_budget=5)
            partial_path = vault.partial_path(spec)
            partial_path.unlink()
            partial_path.symlink_to(Path(temporary) / "outside")
            with self.assertRaises((CurrentRefreshError, OSError)):
                vault.acquire(spec, transport)


class StreamingSQLParserTests(unittest.TestCase):
    def test_insert_parser_handles_every_byte_boundary_and_mysql_escapes(self):
        sql = (
            b"preamble\nINSERT INTO `page` VALUES "
            b"(1,0,'Cafe\\'s_\\0_topic',0),(2,0,'line\\nfeed',1);\n"
            b"INSERT INTO `other` VALUES (9);\n"
        )
        expected = [
            (b"1", b"0", b"Cafe's_\x00_topic", b"0"),
            (b"2", b"0", b"line\nfeed", b"1"),
        ]
        for chunk in range(1, 17):
            self.assertEqual(list(iter_sql_tuples(io.BytesIO(sql), "page", chunk_bytes=chunk)), expected)

    def test_page_parser_binds_reordered_columns_and_preserves_exact_title_bytes(self):
        title = b"Cafe\xcc\x81_with_under_score"
        sql = sql_file(
            "page",
            ("page_title", "page_is_redirect", "page_namespace", "page_id"),
            [(title, 0, 0, 77)],
        )
        self.assertEqual(list(_iter_page_rows(io.BytesIO(sql), 1)), [(77, 0, title, 0)])
        missing = sql_file("page", ("page_id", "page_title", "page_is_redirect"), [(1, title, 0)])
        with self.assertRaises(CurrentRefreshError) as caught:
            list(_iter_page_rows(io.BytesIO(missing), 3))
        self.assertEqual(caught.exception.code, "sql_schema_invalid")

    def test_truncated_statement_and_oversized_field_are_rejected(self):
        with self.assertRaises(CurrentRefreshError) as caught:
            list(iter_sql_tuples(io.BytesIO(b"INSERT INTO `page` VALUES (1,'x'"), "page", chunk_bytes=2))
        self.assertEqual(caught.exception.code, "sql_truncated")
        with mock.patch("hapa_language.wikidict_current_refresh.MAX_SQL_FIELD_BYTES", 3):
            with self.assertRaises(CurrentRefreshError) as oversized:
                list(iter_sql_tuples(io.BytesIO(b"INSERT INTO `page` VALUES ('abcd');"), "page", chunk_bytes=1))
        self.assertEqual(oversized.exception.code, "sql_field_oversize")


class SnapshotBuilderTests(unittest.TestCase):
    def test_receipt_write_failure_removes_complete_snapshot_stage(self):
        from hapa_language import wikidict_current_refresh as refresh_module

        with tempfile.TemporaryDirectory() as temporary:
            state = Path(temporary) / "state"
            _vault, receipts, _ = acquire_fixture(state)
            builder = CurrentRefreshBuilder(state)
            real_write = refresh_module._write_json_exclusive

            def fail_snapshot_receipt(path, value):
                if path.name == "receipt.json" and path.parent.parent == builder.staging:
                    raise CurrentRefreshError(
                        "receipt_write_failed", "fixture snapshot receipt failure"
                    )
                return real_write(path, value)

            with mock.patch(
                "hapa_language.wikidict_current_refresh._write_json_exclusive",
                side_effect=fail_snapshot_receipt,
            ):
                with self.assertRaises(CurrentRefreshError) as failed:
                    builder._build(receipts, synthetic_fixture=True)
            self.assertEqual(failed.exception.code, "receipt_write_failed")
            self.assertEqual(list(builder.staging.iterdir()), [])
            self.assertEqual(
                [path for path in builder.snapshots.rglob("*") if path.is_file()],
                [],
            )

    def test_final_parent_failure_removes_stage_without_touching_prior_snapshot(self):
        from hapa_language import wikidict_current_refresh as refresh_module

        with tempfile.TemporaryDirectory() as temporary:
            state = Path(temporary) / "state"
            _vault, receipts, _ = acquire_fixture(state)
            builder = CurrentRefreshBuilder(state)
            first = builder._build(receipts, synthetic_fixture=True)
            final = builder.snapshots / first["semantic_digest"][:2] / first["semantic_digest"]
            prior = {
                path.relative_to(final).as_posix(): path.read_bytes()
                for path in final.rglob("*")
                if path.is_file()
            }
            real_private_directory = refresh_module._private_directory

            def fail_final_parent(path):
                if path == final.parent:
                    raise CurrentRefreshError(
                        "snapshot_parent_failed", "fixture final-parent failure"
                    )
                return real_private_directory(path)

            with mock.patch(
                "hapa_language.wikidict_current_refresh._private_directory",
                side_effect=fail_final_parent,
            ):
                with self.assertRaises(CurrentRefreshError) as failed:
                    builder._build(receipts, synthetic_fixture=True)
            self.assertEqual(failed.exception.code, "snapshot_parent_failed")
            self.assertEqual(list(builder.staging.iterdir()), [])
            self.assertTrue(final.is_dir())
            self.assertEqual(
                {
                    path.relative_to(final).as_posix(): path.read_bytes()
                    for path in final.rglob("*")
                    if path.is_file()
                },
                prior,
            )

    def test_snapshot_publication_rolls_back_when_capacity_close_fails(self):
        with tempfile.TemporaryDirectory() as temporary:
            state = Path(temporary) / "state"
            _vault, receipts, _ = acquire_fixture(state)
            builder = CurrentRefreshBuilder(state)

            def fail_close():
                raise CurrentRefreshError(
                    "capacity_ledger_write_failed", "fixture close failure"
                )

            with self.assertRaises(CurrentRefreshError) as failed:
                builder._build(
                    receipts,
                    synthetic_fixture=True,
                    capacity_close=fail_close,
                )
            self.assertEqual(failed.exception.code, "capacity_ledger_write_failed")
            snapshot_root = (
                state
                / "wikidict-current-refresh"
                / "snapshots"
                / "sha256"
            )
            self.assertEqual(
                [path for path in snapshot_root.rglob("*") if path.is_file()], []
            )
            staging = (
                state
                / "wikidict-current-refresh"
                / "snapshot-staging"
            )
            self.assertEqual(list(staging.iterdir()), [])

    def test_snapshot_rollback_preserves_concurrent_directory_replacement(self):
        with tempfile.TemporaryDirectory() as temporary:
            state = Path(temporary) / "state"
            _vault, receipts, _ = acquire_fixture(state)
            builder = CurrentRefreshBuilder(state)
            evidence = {}

            def replace_then_fail():
                finals = [
                    path.parent
                    for path in builder.snapshots.rglob("receipt.json")
                ]
                self.assertEqual(len(finals), 1)
                final = finals[0]
                survivor = final.parent / (final.name + "-attempt-owned")
                os.replace(str(final), str(survivor))
                final.mkdir()
                sentinel = final / "unrelated"
                sentinel.write_bytes(b"preserve replacement")
                evidence.update(
                    final=final, survivor=survivor, sentinel=sentinel
                )
                raise CurrentRefreshError(
                    "capacity_ledger_write_failed", "fixture close failure"
                )

            with self.assertRaises(CurrentRefreshError) as failed:
                builder._build(
                    receipts,
                    synthetic_fixture=True,
                    capacity_close=replace_then_fail,
                )
            self.assertEqual(failed.exception.code, "publication_rollback_failed")
            self.assertEqual(
                failed.exception.original_error_code,
                "capacity_ledger_write_failed",
            )
            self.assertEqual(
                evidence["sentinel"].read_bytes(), b"preserve replacement"
            )
            self.assertTrue(evidence["survivor"].is_dir())

    def test_import_batches_are_inside_explicit_transactions(self):
        with tempfile.TemporaryDirectory() as temporary:
            state = Path(temporary) / "state"
            _vault, receipts, _ = acquire_fixture(state)
            statements = []
            original_connect = sqlite3.connect

            def traced_connect(*arguments, **keywords):
                connection = original_connect(*arguments, **keywords)
                connection.set_trace_callback(statements.append)
                return connection

            with mock.patch(
                "hapa_language.wikidict_current_refresh.sqlite3.connect",
                side_effect=traced_connect,
            ):
                CurrentRefreshBuilder(state).build(receipts, synthetic_fixture=True)
        in_transaction = False
        raw_inserts = 0
        transaction_starts = 0
        for statement in statements:
            normalized = statement.strip().upper()
            if normalized.startswith("BEGIN"):
                in_transaction = True
                transaction_starts += 1
            elif normalized.startswith("COMMIT") or normalized.startswith("ROLLBACK"):
                in_transaction = False
            elif normalized.startswith("INSERT INTO RAW_"):
                raw_inserts += 1
                self.assertTrue(in_transaction, statement)
        self.assertGreater(raw_inserts, 0)
        self.assertGreaterEqual(transaction_starts, 18)

    def test_sqlite_progress_guard_enforces_rss_with_bounded_file_backed_temp(self):
        connection = sqlite3.connect(":memory:", isolation_level=None)
        _register_sha256(connection)
        _sqlite_schema(connection)
        self.assertEqual(int(connection.execute("PRAGMA temp_store").fetchone()[0]), 1)
        self.assertEqual(int(connection.execute("PRAGMA cache_size").fetchone()[0]), -65_536)
        self.assertEqual(
            int(connection.execute("PRAGMA temp.cache_size").fetchone()[0]), -65_536
        )
        self.assertGreater(int(connection.execute("PRAGMA cache_spill").fetchone()[0]), 0)
        connection.close()

        with tempfile.TemporaryDirectory() as temporary:
            state = Path(temporary) / "state"
            _vault, receipts, _ = acquire_fixture(state)
            builder = CurrentRefreshBuilder(state)
            with mock.patch(
                "hapa_language.wikidict_current_refresh.SQLITE_PROGRESS_OPCODES", 1
            ), mock.patch(
                "hapa_language.wikidict_current_refresh._current_rss_bytes",
                return_value=9_000_000_000,
            ):
                with self.assertRaises(CurrentRefreshError) as caught:
                    builder.build(receipts, synthetic_fixture=True)
            self.assertEqual(caught.exception.code, "process_rss_exceeded")
            self.assertEqual(list(builder.staging.iterdir()), [])

    def test_sqlite_temp_spill_must_share_the_capacity_gated_stage_volume(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            stage = root / "stage"
            spill = root / "spill"
            stage.mkdir()
            spill.mkdir()
            connection = sqlite3.connect(str(root / "graph.sqlite3"))
            _sqlite_schema(connection)
            original_stat = Path.stat

            def different_device(path, *args, **kwargs):
                details = original_stat(path, *args, **kwargs)
                if path == spill:
                    return mock.Mock(
                        st_mode=details.st_mode, st_dev=details.st_dev + 1
                    )
                return details

            with mock.patch.dict(os.environ, {"SQLITE_TMPDIR": str(spill)}), mock.patch.object(
                Path, "stat", different_device
            ):
                with self.assertRaises(CurrentRefreshError) as caught:
                    _require_sqlite_temp_on_stage_volume(connection, stage)
            connection.close()
            self.assertEqual(caught.exception.code, "sqlite_temp_volume_mismatch")

    def test_semantic_path_and_count_seal_rejects_self_rehashed_tampering(self):
        with tempfile.TemporaryDirectory() as temporary:
            state = Path(temporary) / "state"
            _vault, receipts, _ = acquire_fixture(state)
            built = CurrentRefreshBuilder(state).build(receipts, synthetic_fixture=True)
            directory = snapshot_directory(state, built["semantic_digest"])
            copied = Path(temporary) / "copied-snapshot"
            shutil.copytree(directory, copied)
            with self.assertRaises(CurrentRefreshError) as wrong_path:
                CurrentSnapshotQuery(copied)
            self.assertEqual(wrong_path.exception.code, "snapshot_path_invalid")

            receipt_path = directory / "receipt.json"
            original_receipt = receipt_path.read_bytes()
            count_forgery = json.loads(original_receipt.decode("utf-8"))
            count_forgery["counts"]["directed_topic_edges"] += 1
            count_forgery["receipt_digest"] = _receipt_digest(count_forgery)
            receipt_path.write_text(
                json.dumps(count_forgery, sort_keys=True, separators=(",", ":")) + "\n",
                encoding="utf-8",
            )
            with self.assertRaises(CurrentRefreshError) as wrong_count:
                CurrentSnapshotQuery(directory)
            self.assertEqual(wrong_count.exception.code, "snapshot_semantic_invalid")
            receipt_path.write_bytes(original_receipt)

            database = directory / "graph.sqlite3"
            writer = sqlite3.connect(str(database))
            writer.execute(
                "UPDATE topic_edges SET target_title=? "
                "WHERE source_language='vi' AND target_language='ko' AND qid='Q100'",
                (sqlite3.Binary(b"EVIL!!!"),),
            )
            writer.commit()
            writer.close()
            database_bytes = database.read_bytes()
            semantic_forgery = json.loads(original_receipt.decode("utf-8"))
            semantic_forgery["database_bytes"] = len(database_bytes)
            semantic_forgery["database_sha256"] = hashlib.sha256(database_bytes).hexdigest()
            semantic_forgery["receipt_digest"] = _receipt_digest(semantic_forgery)
            receipt_path.write_text(
                json.dumps(semantic_forgery, sort_keys=True, separators=(",", ":")) + "\n",
                encoding="utf-8",
            )
            with self.assertRaises(CurrentRefreshError) as wrong_semantic:
                CurrentSnapshotQuery(directory)
            self.assertEqual(wrong_semantic.exception.code, "snapshot_semantic_invalid")
            with self.assertRaises(CurrentRefreshError) as unsafe_reuse:
                CurrentRefreshBuilder(state).build(receipts, synthetic_fixture=True)
            self.assertEqual(unsafe_reuse.exception.code, "snapshot_conflict")

    def test_production_builder_stops_at_typed_capacity_debt_before_closure_claims(self):
        with tempfile.TemporaryDirectory() as temporary, mock.patch(
            "hapa_language.wikidict_current_refresh.capacity_preflight",
            return_value={"ok": False, "result": "capacity_blocked"},
        ):
            builder = CurrentRefreshBuilder(Path(temporary) / "state")
            with self.assertRaises(CurrentRefreshError) as caught:
                builder.build_current()
        self.assertEqual(caught.exception.code, "capacity_blocked")

    def test_redirect_resolution_is_bounded_and_quarantines_without_repair(self):
        connection = sqlite3.connect(":memory:", isolation_level=None)
        _register_sha256(connection)
        _sqlite_schema(connection)
        pages = [("en", 1, 0, b"Canonical", 0), ("en", 2, 0, b"Alias", 1)]
        redirects = [("en", 2, 0, b"Canonical", b"", b"")]
        # Nine-hop chain: the first origin is over budget; every later origin
        # that reaches the canonical page in <=8 hops remains independently valid.
        for page_id in range(10, 19):
            pages.append(("en", page_id, 0, ("Chain_%d" % page_id).encode("ascii"), 1))
            target = b"Canonical" if page_id == 18 else ("Chain_%d" % (page_id + 1)).encode("ascii")
            redirects.append(("en", page_id, 0, target, b"", b""))
        pages.extend(
            [
                ("en", 30, 0, b"Cycle_A", 1),
                ("en", 31, 0, b"Cycle_B", 1),
                ("en", 32, 0, b"Cross_NS", 1),
                ("en", 33, 0, b"Cross_Wiki", 1),
                ("en", 34, 0, b"Broken", 1),
            ]
        )
        redirects.extend(
            [
                ("en", 30, 0, b"Cycle_B", b"", b""),
                ("en", 31, 0, b"Cycle_A", b"", b""),
                ("en", 32, 1, b"Canonical", b"", b""),
                ("en", 33, 0, b"Canonical", b"it", b""),
                ("en", 34, 0, b"Missing", b"", b""),
            ]
        )
        connection.executemany("INSERT INTO raw_pages VALUES (?,?,?,?,?)", pages)
        connection.execute(
            "INSERT INTO raw_props VALUES (?,?,?,?,?)",
            ("en", 1, b"wikibase_item", b"Q1", 1),
        )
        connection.executemany("INSERT INTO raw_redirects VALUES (?,?,?,?,?,?)", redirects)
        _derive_snapshot(connection)
        _derive_aliases_and_edges(connection)
        aliases = {
            int(row[0]): (int(row[1]), bytes(row[2]), bytes(row[3]))
            for row in connection.execute(
                "SELECT alias_page_id,redirect_hops,target_title,resolved_canonical_title "
                "FROM redirect_aliases ORDER BY alias_page_id"
            )
        }
        self.assertEqual(aliases[2], (1, b"Canonical", b"Canonical"))
        self.assertNotIn(10, aliases)
        self.assertEqual(aliases[11], (8, b"Chain_12", b"Canonical"))
        self.assertEqual(aliases[18], (1, b"Canonical", b"Canonical"))
        categories = {
            (int(page_id), category)
            for page_id, category in connection.execute(
                "SELECT page_id,category FROM quarantine WHERE page_id IS NOT NULL"
            )
        }
        self.assertIn((10, "over_budget_redirect"), categories)
        self.assertIn((30, "cyclic_redirect"), categories)
        self.assertIn((31, "cyclic_redirect"), categories)
        self.assertIn((32, "cross_namespace_redirect"), categories)
        self.assertIn((33, "cross_wiki_redirect"), categories)
        self.assertIn((34, "broken_redirect"), categories)
        connection.close()

    def test_network_disabled_six_language_rebuild_and_query_proof(self):
        with tempfile.TemporaryDirectory() as temporary:
            state = Path(temporary) / "state"
            _vault, receipts, transport = acquire_fixture(state)
            self.assertEqual(len(receipts), 18)
            self.assertTrue(all(receipt["verified"] for receipt in receipts))
            with mock.patch.object(
                socket, "create_connection", side_effect=AssertionError("network forbidden")
            ), mock.patch(
                "hapa_language.wikidict_current_refresh.urllib.request.OpenerDirector.open",
                side_effect=AssertionError("network forbidden"),
            ):
                receipt = CurrentRefreshBuilder(state, chunk_bytes=11).build(
                    receipts, synthetic_fixture=True
                )
                directory = snapshot_directory(state, receipt["semantic_digest"])
                with CurrentSnapshotQuery(directory) as query:
                    vi_ko = query.alignments("vi", "ko", qid="Q100")
                    ko_vi = query.alignments("ko", "vi", qid="Q100")
                    aliases = query.aliases("en", "Q100")
                    with self.assertRaises(sqlite3.DatabaseError):
                        query._connection.execute("CREATE TABLE forbidden(value TEXT)")
                    with self.assertRaises(sqlite3.DatabaseError):
                        query._connection.execute("ATTACH DATABASE ':memory:' AS attacker")
            self.assertEqual(receipt["truth_state"], "current_staged")
            self.assertTrue(receipt["synthetic_fixture"])
            self.assertFalse(receipt["production_current_coverage_claimed"])
            self.assertFalse(receipt["activation_performed"])
            self.assertFalse(receipt["backup_verified"])
            self.assertEqual(receipt["counts"]["canonical_pages"], 6)
            self.assertEqual(receipt["counts"]["directed_topic_edges"], 30)
            self.assertEqual(receipt["counts"]["wikipedia_redirect_aliases"], 6)
            self.assertGreater(receipt["counts"]["quarantine_rows"], 0)
            self.assertEqual(receipt["measured_vi_ko"], {"vi>ko": 1, "ko>vi": 1})
            self.assertEqual(len(receipt["directed_pair_counts"]), 30)
            self.assertEqual(vi_ko[0]["relation"], RELATION)
            self.assertFalse(vi_ko[0]["lexical_equivalence_claimed"])
            self.assertEqual(vi_ko[0]["source_title_bytes"], TITLES["vi"])
            self.assertEqual(ko_vi[0]["target_title_bytes"], TITLES["vi"])
            self.assertEqual(aliases[0]["alias_title_bytes"], b"Alias_en")
            self.assertEqual(aliases[0]["target_title_bytes"], TITLES["en"])
            self.assertEqual(aliases[0]["alias_kind"], "wikipedia_redirect")
            self.assertEqual(tuple(receipt["forbidden_inferences"]), FORBIDDEN_INFERENCES)
            self.assertNotIn("learning_cards", receipt["counts"])
            self.assertEqual(len(transport.calls), 18)

    def test_semantic_and_physical_rebuild_are_deterministic_across_receipt_arrival_order(self):
        with tempfile.TemporaryDirectory() as first, tempfile.TemporaryDirectory() as second:
            state_a = Path(first) / "state"
            state_b = Path(second) / "state"
            _vault_a, receipts_a, _ = acquire_fixture(state_a, reverse=False)
            _vault_b, receipts_b, _ = acquire_fixture(state_b, reverse=False)
            built_a = CurrentRefreshBuilder(state_a, chunk_bytes=13).build(
                receipts_a, synthetic_fixture=True
            )
            built_b = CurrentRefreshBuilder(state_b, chunk_bytes=7).build(
                list(reversed(receipts_b)), synthetic_fixture=True
            )
            self.assertEqual(built_a["semantic_digest"], built_b["semantic_digest"])
            self.assertEqual(built_a["counts"], built_b["counts"])
            self.assertEqual(built_a["directed_pair_counts"], built_b["directed_pair_counts"])
            self.assertEqual(built_a["database_sha256"], built_b["database_sha256"])

    def test_partial_or_tampered_closure_cannot_build_or_query(self):
        with tempfile.TemporaryDirectory() as temporary:
            state = Path(temporary) / "state"
            vault, receipts, _ = acquire_fixture(state)
            with self.assertRaises(CurrentRefreshError) as incomplete:
                CurrentRefreshBuilder(state).build(receipts[:-1], synthetic_fixture=True)
            self.assertEqual(incomplete.exception.code, "artifact_closure_incomplete")

            tampered = json.loads(json.dumps(receipts[0]))
            tampered["local_sha256"] = "0" * 64
            with self.assertRaises(CurrentRefreshError) as receipt_error:
                CurrentRefreshBuilder(state).build(
                    [tampered] + receipts[1:], synthetic_fixture=True
                )
            self.assertEqual(receipt_error.exception.code, "artifact_receipt_invalid")

            built = CurrentRefreshBuilder(state).build(receipts, synthetic_fixture=True)
            directory = snapshot_directory(state, built["semantic_digest"])
            receipt_path = directory / "receipt.json"
            original_receipt = receipt_path.read_bytes()
            mutated_receipt = json.loads(original_receipt.decode("utf-8"))
            mutated_receipt["production_current_coverage_claimed"] = True
            receipt_path.write_text(json.dumps(mutated_receipt), encoding="utf-8")
            with self.assertRaises(CurrentRefreshError) as receipt_tamper:
                CurrentSnapshotQuery(directory)
            self.assertEqual(receipt_tamper.exception.code, "snapshot_receipt_invalid")
            receipt_path.write_bytes(original_receipt)
            database = directory / "graph.sqlite3"
            with database.open("ab") as handle:
                handle.write(b"tamper")
            with self.assertRaises(CurrentRefreshError) as query_error:
                CurrentSnapshotQuery(directory)
            self.assertEqual(query_error.exception.code, "snapshot_database_invalid")


if __name__ == "__main__":
    unittest.main()
