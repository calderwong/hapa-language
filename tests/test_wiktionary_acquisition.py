import bz2
import hashlib
import json
import os
import tempfile
import threading
import time
import unittest
from dataclasses import replace
from pathlib import Path
from unittest import mock

from hapa_language.wiktionary_acquisition import (
    EXPECTED_MEMBER_COUNT,
    EXPECTED_TOTAL_BYTES,
    FIXTURE_LOCK_SHA256,
    FIXTURE_COHORT_RECEIPT_SCHEMA,
    FIXTURE_INVENTORY_SCHEMA,
    FIXTURE_MEMBER_RECEIPT_SCHEMA,
    FIXTURE_RELATION_RECEIPT_SCHEMA,
    FIXTURE_SOURCE_LOCK_ID,
    FIXTURE_SOURCE_LOCK_SCHEMA,
    LANGUAGES,
    ROLES,
    MEMBER_RECEIPT_SCHEMA,
    RELATION_RECEIPT_SCHEMA,
    WiktionaryAcquirer,
    WiktionaryAcquisitionError,
    WiktionaryMemberSpec,
    WiktionaryStreamingVault,
)


class FixtureResponse:
    def __init__(
        self,
        url,
        data,
        offset,
        *,
        final_url=None,
        content_range=None,
        etag='"fixture-etag"',
        last_modified="Fri, 17 Jul 2026 05:00:00 GMT",
    ):
        self.url = final_url or url
        self.status = 200 if offset == 0 else 206
        self.headers = {
            "Content-Length": str(len(data) - offset),
            "Content-Encoding": "identity",
            "ETag": etag,
            "Last-Modified": last_modified,
        }
        if offset:
            self.headers["Content-Range"] = content_range or "bytes %d-%d/%d" % (
                offset,
                len(data) - 1,
                len(data),
            )
        self._data = data
        self._offset = offset
        self.closed = False
        self.read_sizes = []

    def read(self, size):
        self.read_sizes.append(size)
        value = self._data[self._offset : self._offset + size]
        self._offset += len(value)
        return value

    def close(self):
        self.closed = True


class FixtureTransport:
    def __init__(
        self,
        data_by_url,
        *,
        final_url=None,
        content_range=None,
        etag='"fixture-etag"',
        last_modified="Fri, 17 Jul 2026 05:00:00 GMT",
    ):
        self.data_by_url = data_by_url
        self.final_url = final_url
        self.content_range = content_range
        self.etag = etag
        self.last_modified = last_modified
        self.calls = []
        self.responses = []

    def open(self, url, offset, validators=None):
        self.calls.append((url, offset, validators))
        response = FixtureResponse(
            url,
            self.data_by_url[url],
            offset,
            final_url=self.final_url,
            content_range=self.content_range,
            etag=self.etag,
            last_modified=self.last_modified,
        )
        self.responses.append(response)
        return response


def _dumpstatus(edition, job, xml_filename, xml_url, xml_bytes, publisher_sha1):
    return json.dumps(
        {
            "jobs": {
                job: {
                    "status": "done",
                    "files": {
                        xml_filename: {
                            "size": xml_bytes,
                            "url": xml_url,
                            "sha1": publisher_sha1,
                            "md5": "preserved-but-not-trusted",
                        }
                    },
                }
            }
        },
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")


def fixture_specs():
    lock = FIXTURE_LOCK_SHA256
    data = {}
    specs = []
    for index, language in enumerate(LANGUAGES):
        edition = language + "wiktionary"
        job = "articlesdumprecombine" if language in {"en", "zh"} else "articlesdump"
        xml_filename = language + ".xml.bz2"
        xml_url = "fixture://wiktionary/%s/xml" % language
        xml = bz2.compress(
            (
                '<?xml version="1.0"?><mediawiki><page><title>%s-%d</title></page></mediawiki>'
                % (language, index)
            ).encode("utf-8")
        )
        publisher_sha1 = hashlib.sha1(xml).hexdigest()
        dump_url = "fixture://wiktionary/%s/dumpstatus" % language
        sha_url = "fixture://wiktionary/%s/sha1sums" % language
        dump = _dumpstatus(
            edition,
            job,
            xml_filename,
            xml_url,
            len(xml),
            publisher_sha1,
        )
        sha = (publisher_sha1 + "  " + xml_filename + "\n").encode("ascii")
        data.update({dump_url: dump, sha_url: sha, xml_url: xml})
        common = {
            "language": language,
            "source_edition": edition,
            "source_lock_sha256": lock,
            "source_lock_id": FIXTURE_SOURCE_LOCK_ID,
            "source_lock_schema": FIXTURE_SOURCE_LOCK_SCHEMA,
            "relation_id": "fixture:wiktionary:%s" % language,
            "xml_filename": xml_filename,
            "xml_source_url": xml_url,
            "xml_expected_bytes": len(xml),
            "publisher_sha1": publisher_sha1,
            "dumpstatus_job": job,
            "synthetic_fixture": True,
        }
        specs.extend(
            [
                WiktionaryMemberSpec(
                    member_id="fixture:wiktionary:%s:dumpstatus" % language,
                    filename="dumpstatus.json",
                    source_url=dump_url,
                    expected_bytes=len(dump),
                    role="dumpstatus_json",
                    expected_sha256=hashlib.sha256(dump).hexdigest(),
                    **common,
                ),
                WiktionaryMemberSpec(
                    member_id="fixture:wiktionary:%s:sha1sums" % language,
                    filename=language + "-sha1sums.txt",
                    source_url=sha_url,
                    expected_bytes=len(sha),
                    role="publisher_sha1_manifest",
                    expected_sha256=hashlib.sha256(sha).hexdigest(),
                    **common,
                ),
                WiktionaryMemberSpec(
                    member_id="fixture:wiktionary:%s:xml" % language,
                    filename=xml_filename,
                    source_url=xml_url,
                    expected_bytes=len(xml),
                    role="pages_articles_xml_bz2",
                    expected_sha256=None,
                    **common,
                ),
            ]
        )
    return tuple(specs), data


class WiktionaryStreamingVaultTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.state = Path(self.temporary.name)
        self.specs, self.data = fixture_specs()
        self.vault = WiktionaryStreamingVault(
            self.state, self.specs, chunk_bytes=7, create=True
        )

    def tearDown(self):
        self.temporary.cleanup()

    def _acquire_all(self, skip=None):
        transport = FixtureTransport(self.data)
        for spec in self.specs:
            if spec.member_id == skip:
                continue
            self.vault.acquire(spec, transport, byte_budget=spec.expected_bytes)
        return transport

    def _cohort_publication_paths(self):
        return [
            *(self.vault.relation_receipt_path(language) for language in LANGUAGES),
            self.vault.inventory_path(),
            self.vault.cohort_receipt_path(),
        ]

    def test_bounded_xml_resume_exact_hashes_and_atomic_18_member_closure(self):
        transport = FixtureTransport(self.data)
        for spec in self.specs[:2]:
            receipt = self.vault.acquire(
                spec, transport, byte_budget=spec.expected_bytes
            )
            self.assertTrue(receipt["verified"])
        xml = self.specs[2]
        first = self.vault.acquire(xml, transport, byte_budget=10)
        self.assertFalse(first["verified"])
        self.assertEqual(first["observed_bytes"], 10)
        self.assertEqual(transport.calls[-1][1], 0)
        self.assertEqual(first["transport_validators"]["etag"], '"fixture-etag"')

        while first["verified"] is not True:
            prior = first["observed_bytes"]
            first = self.vault.acquire(xml, transport, byte_budget=10)
            self.assertEqual(transport.calls[-1][1], prior)
        self.assertEqual(first["publisher_sha1"], xml.publisher_sha1)
        self.assertEqual(first["local_sha256"], hashlib.sha256(self.data[xml.source_url]).hexdigest())
        self.assertTrue(all(max(response.read_sizes) <= 7 for response in transport.responses))

    def test_verified_member_revalidates_normal_receipt_before_descriptor_close(self):
        receipt = self.vault.acquire(
            self.specs[0], FixtureTransport(self.data), byte_budget=self.specs[0].expected_bytes
        )
        verified = self.vault.verified_member(self.specs[0], deep=True)
        self.assertIsNotNone(verified)
        self.assertEqual(verified["receipt_sha256"], receipt["receipt_sha256"])

    def test_capacity_callback_is_chunk_cooperative_and_blocks_publication(self):
        transport = FixtureTransport(self.data)
        for spec in self.specs[:2]:
            self.vault.acquire(
                spec, transport, byte_budget=spec.expected_bytes
            )
        xml = self.specs[2]
        calls = []

        def capacity_progress(force=False):
            calls.append(force)
            if force:
                raise WiktionaryAcquisitionError(
                    "capacity_reserve_breached",
                    "fixture reserve crossed",
                    409,
                )

        with self.assertRaises(WiktionaryAcquisitionError) as raised:
            self.vault.acquire(
                xml,
                transport,
                byte_budget=xml.expected_bytes,
                progress=capacity_progress,
            )
        self.assertEqual(raised.exception.code, "capacity_reserve_breached")
        self.assertGreater(sum(item is False for item in calls), 1)
        # The forced check occurs after read/before write, closing the
        # blocked-read race window without trying to quarantine a capacity
        # interruption.
        self.assertEqual(sum(item is True for item in calls), 1)
        partial = self.vault.partial_path(xml)
        self.assertTrue(partial.is_file())
        self.assertEqual(partial.stat().st_size, 0)
        self.assertFalse(self.vault.partial_receipt_path(xml).exists())
        digest = hashlib.sha256(self.data[xml.source_url]).hexdigest()
        self.assertFalse(self.vault.object_path(digest).exists())
        self.assertFalse(self.vault.member_receipt_path(xml).exists())
        self.assertEqual(list(self.vault.quarantine.iterdir()), [])

        receipt = self.vault.acquire(
            xml,
            transport,
            byte_budget=xml.expected_bytes,
        )
        self.assertTrue(receipt["verified"])

        with self.assertRaises(WiktionaryAcquisitionError) as incomplete:
            self.vault.seal_cohort()
        self.assertEqual(incomplete.exception.code, "relation_incomplete")

        for spec in self.specs[3:]:
            receipt = self.vault.acquire(spec, transport, byte_budget=spec.expected_bytes)
            self.assertTrue(receipt["verified"])
            self.assertFalse(receipt["queryable"])
        cohort = self.vault.seal_cohort()
        self.assertEqual(cohort["schema"], FIXTURE_COHORT_RECEIPT_SCHEMA)
        self.assertEqual(cohort["member_count"], EXPECTED_MEMBER_COUNT)
        self.assertEqual(cohort["relation_count"], 6)
        self.assertTrue(cohort["atomic_18_of_18_closure"])
        self.assertFalse(cohort["extraction_eligible"])
        inventory = self.vault.verified_inventory(deep=True)
        self.assertEqual(inventory["schema"], FIXTURE_INVENTORY_SCHEMA)
        self.assertEqual(
            self.vault.verified_relation("en", deep=True)["schema"],
            FIXTURE_RELATION_RECEIPT_SCHEMA,
        )
        self.assertNotEqual(
            self.vault.verified_relation("en", deep=False)["schema"],
            RELATION_RECEIPT_SCHEMA,
        )
        self.assertEqual(inventory["role_counts"], {role: 6 for role in ROLES})
        self.assertEqual(inventory["expected_total_bytes"], sum(map(len, self.data.values())))
        self.assertEqual(self.vault.verified_cohort(deep=True), cohort)

    def test_synthetic_receipts_have_distinct_lock_schema_and_storage_identity(self):
        receipt = self.vault.acquire(
            self.specs[0],
            FixtureTransport(self.data),
            byte_budget=self.specs[0].expected_bytes,
        )
        self.assertEqual(receipt["schema"], FIXTURE_MEMBER_RECEIPT_SCHEMA)
        self.assertNotEqual(receipt["schema"], MEMBER_RECEIPT_SCHEMA)
        self.assertEqual(receipt["source_lock_id"], FIXTURE_SOURCE_LOCK_ID)
        self.assertEqual(receipt["source_lock_schema"], FIXTURE_SOURCE_LOCK_SCHEMA)
        self.assertEqual(receipt["source_lock_sha256"], FIXTURE_LOCK_SHA256)
        self.assertTrue(receipt["synthetic"])
        self.assertTrue(receipt["member"]["synthetic_fixture"])
        self.assertEqual(self.vault.root.name, "wiktionary-acquisition-fixtures")

        production = WiktionaryAcquirer(self.state, create=True)
        self.assertEqual(production.vault.root.name, "wiktionary-acquisition")
        status = production.status()
        self.assertEqual(status["receipt_members"], 0)
        self.assertEqual(status["verified_members"], 0)
        self.assertFalse(status["cohort_sealed"])
        self.assertEqual(
            status["integrity_evaluation"],
            "receipt_and_length_only_no_current_content_rehash",
        )
        schema = json.loads(
            (
                Path(__file__).resolve().parents[1]
                / "schemas"
                / "wiktionary-acquisition-custody.schema.json"
            ).read_text(encoding="utf-8")
        )
        production_member = schema["$defs"]["memberReceipt"]["properties"]
        self.assertEqual(production_member["schema"]["const"], MEMBER_RECEIPT_SCHEMA)
        self.assertEqual(production_member["source_lock_id"]["const"], "source-lock:wiktionary:core-six:20260701")
        self.assertEqual(production_member["source_lock_sha256"]["const"], production.source_lock["manifest_sha256"])
        self.assertFalse(production_member["synthetic"]["const"])

    def test_status_never_turns_shallow_receipt_presence_into_current_integrity(self):
        production = WiktionaryAcquirer(self.state, create=True)
        calls = []

        class ReceiptOnlyVault:
            quarantine = self.state / "receipt-only-quarantine-does-not-exist"
            specs_by_language = production.vault.specs_by_language

            @staticmethod
            def verified_member(_spec, *, deep):
                calls.append(("member", deep))
                return {"local_sha256": "1" * 64}

            @staticmethod
            def verified_relation(_language, *, deep):
                calls.append(("relation", deep))
                return {"receipt_sha256": "2" * 64}

            @staticmethod
            def verified_cohort(*, deep):
                calls.append(("cohort", deep))
                return {"receipt_sha256": "3" * 64, "inventory_sha256": "4" * 64}

            @staticmethod
            def spec_id(_spec):
                return "unused"

            def partial_path(self, _spec):
                return self.quarantine / "unused"

        production.vault = ReceiptOnlyVault()
        status = production.status()
        self.assertEqual(status["receipt_members"], 18)
        self.assertEqual(status["relation_receipts"], 6)
        self.assertEqual(status["verified_members"], 0)
        self.assertEqual(status["verified_relations"], 0)
        self.assertTrue(status["cohort_receipt_present"])
        self.assertFalse(status["cohort_sealed"])
        self.assertFalse(
            status["production_readiness"]["gates"][
                "atomic_18_member_6_relation_cohort_present"
            ]
        )
        self.assertTrue(calls)
        self.assertTrue(all(deep is False for _kind, deep in calls))

    def test_final_barrier_rejects_same_length_post_relation_corruption(self):
        self._acquire_all()
        original = self.vault._seal_inventory_unlocked
        xml = self.specs[2]
        receipt = self.vault.verified_member(xml, deep=True)
        self.assertIsNotNone(receipt)
        target = self.vault.object_path(receipt["local_sha256"])

        def corrupt_after_inventory():
            inventory = original()
            before = target.stat().st_size
            with target.open("r+b") as stream:
                stream.seek(0)
                first = stream.read(1)
                stream.seek(0)
                stream.write(bytes([first[0] ^ 1]))
                stream.flush()
                os.fsync(stream.fileno())
            self.assertEqual(target.stat().st_size, before)
            return inventory

        self.vault._seal_inventory_unlocked = corrupt_after_inventory
        with self.assertRaises(WiktionaryAcquisitionError) as caught:
            self.vault.seal_cohort()
        self.assertEqual(caught.exception.code, "object_integrity_failed")
        self.assertTrue(
            all(
                not self.vault.relation_receipt_path(code).exists()
                for code in LANGUAGES
            )
        )
        self.assertFalse(self.vault.inventory_path().exists())
        self.assertFalse(self.vault.cohort_receipt_path().exists())

    def test_public_inventory_seal_requires_current_deep_integrity(self):
        self._acquire_all()
        for language in LANGUAGES:
            self.vault.seal_relation(language)
        xml = self.specs[2]
        receipt = self.vault.verified_member(xml, deep=True)
        self.assertIsNotNone(receipt)
        target = self.vault.object_path(receipt["local_sha256"])
        before = target.stat().st_size
        with target.open("r+b") as stream:
            first = stream.read(1)
            stream.seek(0)
            stream.write(bytes([first[0] ^ 1]))
            stream.flush()
            os.fsync(stream.fileno())
        self.assertEqual(target.stat().st_size, before)

        with self.assertRaises(WiktionaryAcquisitionError) as caught:
            self.vault.seal_inventory()
        self.assertEqual(caught.exception.code, "object_integrity_failed")
        self.assertFalse(self.vault.inventory_path().exists())

    def test_cohort_wide_exclusive_lock_blocks_cooperative_acquisition(self):
        self._acquire_all()
        entered = threading.Event()
        release = threading.Event()
        acquired = threading.Event()
        errors = []
        original = self.vault._seal_relation_unlocked
        first = [True]

        def delayed(language, *, progress=None):
            if first[0]:
                first[0] = False
                entered.set()
                if not release.wait(2):
                    raise AssertionError("fixture lock release timed out")
            return original(language, progress=progress)

        self.vault._seal_relation_unlocked = delayed

        def seal():
            try:
                self.vault.seal_cohort()
            except Exception as exc:  # pragma: no cover - assertion reports detail
                errors.append(exc)

        transport = FixtureTransport(self.data)

        def acquire():
            try:
                self.vault.acquire(
                    self.specs[0], transport, byte_budget=self.specs[0].expected_bytes
                )
                acquired.set()
            except Exception as exc:  # pragma: no cover - assertion reports detail
                errors.append(exc)

        seal_thread = threading.Thread(target=seal)
        seal_thread.start()
        self.assertTrue(entered.wait(1))
        acquire_thread = threading.Thread(target=acquire)
        acquire_thread.start()
        time.sleep(0.05)
        self.assertFalse(acquired.is_set())
        release.set()
        seal_thread.join(3)
        acquire_thread.join(3)
        self.assertFalse(seal_thread.is_alive())
        self.assertFalse(acquire_thread.is_alive())
        self.assertEqual(errors, [])
        self.assertTrue(acquired.is_set())
        self.assertEqual(transport.calls, [])

    def test_closed_enumeration_rejects_unknown_and_symlink_without_cas_count_claim(self):
        self._acquire_all()
        unknown = self.vault.receipts / "unknown.json"
        unknown.write_text("{}\n", encoding="utf-8")
        unknown.chmod(0o600)
        with self.assertRaises(WiktionaryAcquisitionError) as extra:
            self.vault.seal_cohort()
        self.assertEqual(extra.exception.code, "managed_closure_extra_or_missing")
        unknown.unlink()

        symlink = self.vault.partials / "unknown.partial"
        symlink.symlink_to(self.vault.object_path(
            self.vault.verified_member(self.specs[0], deep=True)["local_sha256"]
        ))
        with self.assertRaises(WiktionaryAcquisitionError) as linked:
            self.vault.seal_cohort()
        self.assertEqual(linked.exception.code, "managed_closure_symlink")
        symlink.unlink()

        cohort = self.vault.seal_cohort()
        inventory = self.vault.verified_inventory(deep=True)
        closure = inventory["managed_closure"]
        receipts = [
            self.vault.verified_member(spec, deep=False) for spec in self.specs
        ]
        self.assertEqual(closure["artifact_identity_count"], 18)
        self.assertEqual(closure["object_reference_count"], 18)
        self.assertEqual(
            closure["unique_cas_object_count"],
            len({row["local_sha256"] for row in receipts}),
        )
        self.assertTrue(closure["cas_deduplication_by_digest"])
        self.assertEqual(self.vault.verified_cohort(deep=True), cohort)

    def test_owner_mode_single_link_and_directory_identity_are_strict(self):
        receipt = self.vault.acquire(
            self.specs[0],
            FixtureTransport(self.data),
            byte_budget=self.specs[0].expected_bytes,
        )
        target = self.vault.object_path(receipt["local_sha256"])
        target.chmod(0o640)
        with self.assertRaises(WiktionaryAcquisitionError) as mode:
            self.vault.verified_member(self.specs[0], deep=True)
        self.assertEqual(mode.exception.code, "unsafe_managed_file")
        target.chmod(0o600)

        alias = self.state / "hardlink"
        os.link(target, alias)
        try:
            with self.assertRaises(WiktionaryAcquisitionError) as linked:
                self.vault.verified_member(self.specs[0], deep=True)
            self.assertEqual(linked.exception.code, "unsafe_managed_file")
        finally:
            alias.unlink()

        self.vault.receipts.chmod(0o750)
        try:
            with self.assertRaises(WiktionaryAcquisitionError) as directory:
                self.vault.verified_member(self.specs[0], deep=False)
            self.assertEqual(directory.exception.code, "unsafe_managed_path")
        finally:
            self.vault.receipts.chmod(0o700)
    def test_capacity_close_failure_rolls_back_member_publication_for_resume(self):
        transport = FixtureTransport(self.data)
        for spec in self.specs[:2]:
            self.vault.acquire(
                spec, transport, byte_budget=spec.expected_bytes
            )
        xml = self.specs[2]

        def fail_close():
            raise WiktionaryAcquisitionError(
                "capacity_ledger_write_failed", "fixture close failure", 503
            )

        with self.assertRaises(WiktionaryAcquisitionError) as failed:
            self.vault.acquire(
                xml,
                transport,
                byte_budget=xml.expected_bytes,
                capacity_close=fail_close,
            )
        self.assertEqual(failed.exception.code, "capacity_ledger_write_failed")
        digest = hashlib.sha256(self.data[xml.source_url]).hexdigest()
        self.assertFalse(self.vault.object_path(digest).exists())
        self.assertFalse(self.vault.member_receipt_path(xml).exists())
        self.assertEqual(
            self.vault.partial_path(xml).read_bytes(), self.data[xml.source_url]
        )
        self.assertTrue(self.vault.partial_receipt_path(xml).is_file())

        receipt = self.vault.acquire(
            xml, transport, byte_budget=xml.expected_bytes
        )
        self.assertTrue(receipt["verified"])
        self.assertFalse(self.vault.partial_path(xml).exists())

    def test_receipt_partial_write_or_fsync_failure_is_cleanly_retryable(self):
        from hapa_language import wiktionary_acquisition as acquisition_module

        for mode in ("partial_write", "fsync"):
            with self.subTest(mode=mode), tempfile.TemporaryDirectory() as temporary:
                vault = WiktionaryStreamingVault(
                    Path(temporary), self.specs, chunk_bytes=7, create=True
                )
                transport = FixtureTransport(self.data)
                for relation_spec in self.specs[:2]:
                    vault.acquire(
                        relation_spec,
                        transport,
                        byte_budget=relation_spec.expected_bytes,
                    )
                xml = self.specs[2]
                if mode == "partial_write":
                    real_write_all = acquisition_module._write_all
                    failed_once = {"value": False}

                    def partial_then_fail(descriptor, value):
                        if (
                            not failed_once["value"]
                            and bytes(value).startswith(b"{")
                        ):
                            failed_once["value"] = True
                            os.write(descriptor, bytes(value[:17]))
                            raise OSError("fixture torn receipt write")
                        return real_write_all(descriptor, value)

                    patcher = mock.patch(
                        "hapa_language.wiktionary_acquisition._write_all",
                        side_effect=partial_then_fail,
                    )
                else:
                    real_fsync = acquisition_module._fsync_receipt_file
                    fsync_calls = {"count": 0}

                    def fail_first_fsync(descriptor):
                        fsync_calls["count"] += 1
                        if fsync_calls["count"] == 1:
                            raise OSError("fixture receipt fsync failure")
                        return real_fsync(descriptor)

                    patcher = mock.patch(
                        "hapa_language.wiktionary_acquisition._fsync_receipt_file",
                        side_effect=fail_first_fsync,
                    )
                with patcher:
                    with self.assertRaises(OSError):
                        vault.acquire(
                            xml, transport, byte_budget=xml.expected_bytes
                        )
                receipt_path = vault.member_receipt_path(xml)
                digest = hashlib.sha256(self.data[xml.source_url]).hexdigest()
                self.assertFalse(receipt_path.exists())
                self.assertFalse(vault.object_path(digest).exists())
                self.assertEqual(
                    vault.partial_path(xml).read_bytes(), self.data[xml.source_url]
                )
                self.assertEqual(
                    list(receipt_path.parent.glob(".receipt-stage-*")), []
                )

                receipt = vault.acquire(
                    xml, transport, byte_budget=xml.expected_bytes
                )
                prior = receipt_path.read_bytes()
                self.assertTrue(receipt["verified"])
                with self.assertRaises(FileExistsError):
                    acquisition_module._write_json_exclusive(receipt_path, receipt)
                self.assertEqual(receipt_path.read_bytes(), prior)
                self.assertEqual(
                    vault.acquire(xml, transport, byte_budget=xml.expected_bytes),
                    receipt,
                )

    def test_receipt_reader_accepts_and_preserves_exact_crash_alias(self):
        from hapa_language import wiktionary_acquisition as acquisition_module

        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            path = root / "receipt.json"
            value = {"schema": "fixture.receipt.v1", "value": 1}
            acquisition_module._write_json_exclusive(path, value)
            alias = root / (".receipt-stage-" + "a" * 32)
            os.link(str(path), str(alias), follow_symlinks=False)

            self.assertEqual(acquisition_module._read_json(path), value)
            self.assertEqual(path.stat().st_nlink, 2)
            self.assertEqual(alias.read_bytes(), path.read_bytes())

    def test_cohort_seal_is_one_capacity_transaction_and_preserves_prior_targets(self):
        self._acquire_all()
        publications = self._cohort_publication_paths()
        forced = {"count": 0}

        def fail_old_post_seal_check(force=False):
            if force:
                forced["count"] += 1
                if forced["count"] == 3:
                    raise WiktionaryAcquisitionError(
                        "capacity_reserve_breached",
                        "fixture third forced reservation check",
                        409,
                    )

        # Reproduce the job's first forced check before entering the cohort
        # transaction.  The transaction's pre/post checks are numbers two and
        # three, so the old post-seal failure occurs after all eight writes.
        fail_old_post_seal_check(True)
        with self.assertRaises(WiktionaryAcquisitionError) as capacity_failed:
            self.vault.seal_cohort(progress=fail_old_post_seal_check)
        self.assertEqual(
            capacity_failed.exception.code, "capacity_reserve_breached"
        )
        self.assertEqual(forced["count"], 3)
        self.assertTrue(all(not path.exists() for path in publications))

        prior_relation = self.vault.seal_relation("en")
        prior_path = self.vault.relation_receipt_path("en")
        prior_bytes = prior_path.read_bytes()

        def fail_close():
            raise WiktionaryAcquisitionError(
                "capacity_ledger_write_failed", "fixture close failure", 503
            )

        with self.assertRaises(WiktionaryAcquisitionError) as close_failed:
            self.vault.seal_cohort(capacity_close=fail_close)
        self.assertEqual(
            close_failed.exception.code, "capacity_ledger_write_failed"
        )
        self.assertEqual(prior_path.read_bytes(), prior_bytes)
        self.assertEqual(self.vault.verified_relation("en", deep=True), prior_relation)
        self.assertTrue(
            all(not path.exists() for path in publications if path != prior_path)
        )

        interrupted = {"count": 0}

        def interrupt_post_publication(force=False):
            if force:
                interrupted["count"] += 1
                if interrupted["count"] == 2:
                    raise KeyboardInterrupt("fixture interruption")

        with self.assertRaises(KeyboardInterrupt):
            self.vault.seal_cohort(progress=interrupt_post_publication)
        self.assertEqual(prior_path.read_bytes(), prior_bytes)
        self.assertTrue(
            all(not path.exists() for path in publications if path != prior_path)
        )

        cohort = self.vault.seal_cohort()
        self.assertEqual(self.vault.verified_cohort(deep=True), cohort)
        self.assertTrue(all(path.is_file() for path in publications))

    def test_cohort_rollback_never_unlinks_concurrent_receipt_replacement(self):
        self._acquire_all()
        publications = self._cohort_publication_paths()
        victim = self.vault.relation_receipt_path("en")
        replacement = b"unrelated concurrent receipt replacement\n"

        def replace_then_fail():
            self.assertTrue(victim.is_file())
            victim.unlink()
            victim.write_bytes(replacement)
            raise WiktionaryAcquisitionError(
                "capacity_ledger_write_failed", "fixture close failure", 503
            )

        with self.assertRaises(WiktionaryAcquisitionError) as failed:
            self.vault.seal_cohort(capacity_close=replace_then_fail)
        self.assertEqual(
            failed.exception.code, "cohort_publication_rollback_failed"
        )
        self.assertEqual(
            failed.exception.original_error_code,
            "capacity_ledger_write_failed",
        )
        self.assertEqual(victim.read_bytes(), replacement)
        self.assertTrue(
            all(
                not path.exists()
                for path in publications
                if path != victim
            )
        )

    def test_quarantine_publication_rolls_back_at_every_capacity_boundary(self):
        spec = self.specs[2]
        payload = self.data[spec.source_url][:11]
        prior_bytes = b'{"fixture":"validator-bound-prior"}\n'
        for fail_at in (1, 2, 3, 4):
            with self.subTest(fail_at=fail_at):
                state = self.state / ("quarantine-rollback-%d" % fail_at)
                state.mkdir(mode=0o700)
                vault = WiktionaryStreamingVault(
                    state, self.specs, chunk_bytes=7, create=True
                )
                partial = vault.partial_path(spec)
                partial_receipt = vault.partial_receipt_path(spec)
                partial.write_bytes(payload)
                partial_receipt.write_bytes(prior_bytes)
                calls = {"count": 0}

                def progress(force):
                    self.assertTrue(force)
                    calls["count"] += 1
                    if calls["count"] == fail_at:
                        raise WiktionaryAcquisitionError(
                            "capacity_reserve_breached",
                            "fixture quarantine guard",
                            409,
                        )

                with self.assertRaises(WiktionaryAcquisitionError) as blocked:
                    vault._quarantine_partial(
                        spec,
                        "fixture_quarantine_failure",
                        progress=progress,
                    )
                self.assertEqual(
                    blocked.exception.code, "capacity_reserve_breached"
                )
                self.assertEqual(partial.read_bytes(), payload)
                self.assertEqual(partial_receipt.read_bytes(), prior_bytes)
                self.assertEqual(list(vault.quarantine.iterdir()), [])

    def test_metadata_is_exact_non_resumable_and_semantically_bound(self):
        dump = self.specs[0]
        with self.assertRaises(WiktionaryAcquisitionError) as budget:
            self.vault.acquire(dump, FixtureTransport(self.data), byte_budget=dump.expected_bytes - 1)
        self.assertEqual(budget.exception.code, "metadata_budget_too_small")

        tampered = json.loads(self.data[dump.source_url])
        tampered["jobs"][dump.dumpstatus_job]["status"] = "failed"
        raw = json.dumps(tampered, sort_keys=True, separators=(",", ":")).encode()
        changed = replace(dump, expected_bytes=len(raw), expected_sha256=hashlib.sha256(raw).hexdigest())
        specs = (changed,) + self.specs[1:]
        state = self.state / "wrong-job"
        state.mkdir(mode=0o700)
        vault = WiktionaryStreamingVault(state, specs, chunk_bytes=11, create=True)
        with self.assertRaises(WiktionaryAcquisitionError) as denied:
            vault.acquire(changed, FixtureTransport({**self.data, changed.source_url: raw}), byte_budget=len(raw))
        self.assertEqual(denied.exception.code, "dumpstatus_relation_invalid")

        sha = self.specs[1]
        duplicate = self.data[sha.source_url] * 2
        changed_sha = replace(sha, expected_bytes=len(duplicate), expected_sha256=hashlib.sha256(duplicate).hexdigest())
        specs = (self.specs[0], changed_sha) + self.specs[2:]
        state = self.state / "duplicate-sha"
        state.mkdir(mode=0o700)
        vault = WiktionaryStreamingVault(state, specs, chunk_bytes=11, create=True)
        with self.assertRaises(WiktionaryAcquisitionError) as duplicate_error:
            vault.acquire(changed_sha, FixtureTransport({**self.data, changed_sha.source_url: duplicate}), byte_budget=len(duplicate))
        self.assertEqual(duplicate_error.exception.code, "sha1_manifest_relation_invalid")

    def test_dumpstatus_url_size_sha_and_cross_job_conflicts_fail_closed(self):
        original = self.specs[0]
        original_value = json.loads(self.data[original.source_url])
        cases = []
        for field, value in (
            ("url", "https://example.test/wrong"),
            ("size", original.xml_expected_bytes + 1),
            ("sha1", "0" * 40),
        ):
            changed = json.loads(json.dumps(original_value))
            changed["jobs"][original.dumpstatus_job]["files"][original.xml_filename][field] = value
            cases.append((field, changed, "dumpstatus_relation_invalid"))
        conflict = json.loads(json.dumps(original_value))
        conflict["jobs"]["otherjob"] = {
            "status": "done",
            "files": {
                original.xml_filename: dict(
                    conflict["jobs"][original.dumpstatus_job]["files"][original.xml_filename]
                )
            },
        }
        cases.append(("cross_job", conflict, "dumpstatus_relation_conflict"))
        for index, (label, value, code) in enumerate(cases):
            raw = json.dumps(value, sort_keys=True, separators=(",", ":")).encode()
            changed_spec = replace(
                original,
                expected_bytes=len(raw),
                expected_sha256=hashlib.sha256(raw).hexdigest(),
            )
            specs = (changed_spec,) + self.specs[1:]
            state = self.state / ("dumpstatus-%d" % index)
            state.mkdir(mode=0o700)
            vault = WiktionaryStreamingVault(state, specs, chunk_bytes=17, create=True)
            with self.subTest(label=label), self.assertRaises(WiktionaryAcquisitionError) as caught:
                vault.acquire(
                    changed_spec,
                    FixtureTransport({**self.data, changed_spec.source_url: raw}),
                    byte_budget=len(raw),
                )
            self.assertEqual(caught.exception.code, code)

    def test_metadata_byte_drift_and_oversize_fail_before_publication(self):
        spec = self.specs[0]
        changed = bytearray(self.data[spec.source_url])
        changed[-2] = changed[-2] ^ 1
        with self.assertRaises(WiktionaryAcquisitionError) as drift:
            self.vault.acquire(
                spec,
                FixtureTransport({**self.data, spec.source_url: bytes(changed)}),
                byte_budget=spec.expected_bytes,
            )
        self.assertEqual(drift.exception.code, "metadata_sha256_mismatch")

        state = self.state / "metadata-oversize"
        state.mkdir(mode=0o700)
        vault = WiktionaryStreamingVault(state, self.specs, chunk_bytes=19, create=True)
        with self.assertRaises(WiktionaryAcquisitionError) as oversize:
            vault.acquire(
                spec,
                FixtureTransport({**self.data, spec.source_url: self.data[spec.source_url] + b"x"}),
                byte_budget=spec.expected_bytes,
            )
        self.assertEqual(oversize.exception.code, "content_length_invalid")

    def test_redirect_validator_drift_and_bad_range_fail_closed(self):
        dump = self.specs[0]
        redirect = FixtureTransport(self.data, final_url="fixture://elsewhere")
        with self.assertRaises(WiktionaryAcquisitionError) as drift:
            self.vault.acquire(dump, redirect, byte_budget=dump.expected_bytes)
        self.assertEqual(drift.exception.code, "redirect_or_url_drift")
        self.assertTrue(any(self.vault.quarantine.iterdir()))

        xml = self.specs[2]
        self.vault.acquire(xml, FixtureTransport(self.data), byte_budget=7)
        changed = FixtureTransport(self.data, etag='"changed"')
        with self.assertRaises(WiktionaryAcquisitionError) as denied:
            self.vault.acquire(xml, changed, byte_budget=7)
        self.assertEqual(denied.exception.code, "resume_validator_drift")
        self.assertFalse(self.vault.partial_path(xml).exists())

        state = self.state / "range"
        state.mkdir(mode=0o700)
        vault = WiktionaryStreamingVault(state, self.specs, chunk_bytes=7, create=True)
        vault.acquire(xml, FixtureTransport(self.data), byte_budget=7)
        bad_range = FixtureTransport(self.data, content_range="bytes 0-1/2")
        with self.assertRaises(WiktionaryAcquisitionError) as bad:
            vault.acquire(xml, bad_range, byte_budget=7)
        self.assertEqual(bad.exception.code, "resume_range_invalid")

    def test_xml_trailing_malformed_and_object_tamper_fail_offline(self):
        xml = self.specs[2]
        trailing = self.data[xml.source_url] + b"trailing"
        changed = replace(
            xml,
            expected_bytes=len(trailing),
            xml_expected_bytes=len(trailing),
            publisher_sha1=hashlib.sha1(trailing).hexdigest(),
        )
        specs = self.specs[:2] + (changed,) + self.specs[3:]
        state = self.state / "trailing"
        state.mkdir(mode=0o700)
        vault = WiktionaryStreamingVault(state, specs, chunk_bytes=13, create=True)
        with self.assertRaises(WiktionaryAcquisitionError) as invalid:
            vault.acquire(changed, FixtureTransport({**self.data, changed.source_url: trailing}), byte_budget=len(trailing))
        self.assertEqual(invalid.exception.code, "xml_trailing_data")

        malformed_xml = bz2.compress(b"<mediawiki><page></mediawiki>")
        malformed = replace(
            xml,
            expected_bytes=len(malformed_xml),
            xml_expected_bytes=len(malformed_xml),
            publisher_sha1=hashlib.sha1(malformed_xml).hexdigest(),
        )
        specs = self.specs[:2] + (malformed,) + self.specs[3:]
        state = self.state / "malformed"
        state.mkdir(mode=0o700)
        vault = WiktionaryStreamingVault(state, specs, chunk_bytes=13, create=True)
        with self.assertRaises(WiktionaryAcquisitionError) as malformed_error:
            vault.acquire(
                malformed,
                FixtureTransport({**self.data, malformed.source_url: malformed_xml}),
                byte_budget=len(malformed_xml),
            )
        self.assertEqual(malformed_error.exception.code, "xml_stream_invalid")

        receipt = self.vault.acquire(
            xml, FixtureTransport(self.data), byte_budget=xml.expected_bytes
        )
        object_path = self.vault.object_path(receipt["local_sha256"])
        with object_path.open("r+b") as stream:
            stream.seek(0)
            stream.write(b"X")
            stream.flush()
        with self.assertRaises(WiktionaryAcquisitionError) as tampered:
            self.vault.verified_member(xml, deep=True)
        self.assertEqual(tampered.exception.code, "object_integrity_failed")

    def test_xml_interruption_resume_and_verified_idempotency(self):
        xml = self.specs[2]

        class InterruptedResponse(FixtureResponse):
            def read(self, size):
                if self._offset >= 14:
                    raise OSError("fixture interruption")
                return super().read(min(size, 7))

        class InterruptedTransport(FixtureTransport):
            def open(self, url, offset, validators=None):
                self.calls.append((url, offset, validators))
                response = InterruptedResponse(url, self.data_by_url[url], offset)
                self.responses.append(response)
                return response

        with self.assertRaises(WiktionaryAcquisitionError) as interrupted:
            self.vault.acquire(
                xml, InterruptedTransport(self.data), byte_budget=xml.expected_bytes
            )
        self.assertEqual(interrupted.exception.code, "fetch_interrupted")
        partial = json.loads(
            self.vault.partial_receipt_path(xml).read_text(encoding="utf-8")
        )
        self.assertEqual(partial["observed_bytes"], 14)
        resumed_transport = FixtureTransport(self.data)
        receipt = self.vault.acquire(
            xml, resumed_transport, byte_budget=xml.expected_bytes
        )
        self.assertTrue(receipt["verified"])
        self.assertEqual(resumed_transport.calls[0][1], 14)
        unused = FixtureTransport(self.data)
        self.assertEqual(
            self.vault.acquire(xml, unused, byte_budget=xml.expected_bytes), receipt
        )
        self.assertEqual(unused.calls, [])

    def test_seventeen_of_eighteen_never_publishes_inventory_or_cohort(self):
        self._acquire_all(skip=self.specs[-1].member_id)
        with self.assertRaises(WiktionaryAcquisitionError):
            self.vault.seal_cohort()
        self.assertFalse(self.vault.inventory_path().exists())
        self.assertFalse(self.vault.cohort_receipt_path().exists())
        self.assertEqual(EXPECTED_TOTAL_BYTES, 2_161_846_753)


if __name__ == "__main__":
    unittest.main()
