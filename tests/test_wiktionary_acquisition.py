import hashlib
import tempfile
import unittest
from pathlib import Path

from hapa_language.wiktionary_acquisition import (
    LANGUAGES,
    WiktionaryAcquisitionError,
    WiktionaryMemberSpec,
    WiktionaryStreamingVault,
)


class FixtureResponse:
    def __init__(self, url, data, offset, *, final_url=None, content_range=None):
        self.url = final_url or url
        self.status = 200 if offset == 0 else 206
        self.headers = {
            "Content-Length": str(len(data) - offset),
            "Content-Encoding": "identity",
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
    def __init__(self, data_by_url, *, final_url=None, content_range=None):
        self.data_by_url = data_by_url
        self.final_url = final_url
        self.content_range = content_range
        self.calls = []
        self.responses = []

    def open(self, url, offset):
        self.calls.append((url, offset))
        response = FixtureResponse(
            url,
            self.data_by_url[url],
            offset,
            final_url=self.final_url,
            content_range=self.content_range,
        )
        self.responses.append(response)
        return response


def fixture_specs():
    lock = "a" * 64
    data = {}
    specs = []
    for index, language in enumerate(LANGUAGES):
        value = ((language + "-%02d" % index).encode("ascii") * 9) + b"!"
        url = "fixture://wiktionary/%s" % language
        data[url] = value
        specs.append(
            WiktionaryMemberSpec(
                member_id="fixture:wiktionary:%s" % language,
                language=language,
                source_edition=language + "wiktionary",
                filename=language + ".xml.bz2",
                source_url=url,
                expected_bytes=len(value),
                publisher_sha1=hashlib.sha1(value).hexdigest(),
                source_lock_sha256=lock,
                synthetic_fixture=True,
            )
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

    def test_bounded_resume_exact_hashes_and_atomic_six_member_closure(self):
        transport = FixtureTransport(self.data)
        first = self.vault.acquire(self.specs[0], transport, byte_budget=10)
        self.assertFalse(first["verified"])
        self.assertEqual(first["observed_bytes"], 10)
        self.assertEqual(transport.calls[-1], (self.specs[0].source_url, 0))

        while first["verified"] is not True:
            prior = first["observed_bytes"]
            first = self.vault.acquire(self.specs[0], transport, byte_budget=10)
            self.assertEqual(transport.calls[-1][1], prior)
        self.assertEqual(first["publisher_sha1"], self.specs[0].publisher_sha1)
        self.assertEqual(
            first["local_sha256"], hashlib.sha256(self.data[self.specs[0].source_url]).hexdigest()
        )
        self.assertTrue(all(max(response.read_sizes) <= 7 for response in transport.responses))

        with self.assertRaises(WiktionaryAcquisitionError) as incomplete:
            self.vault.seal_cohort()
        self.assertEqual(incomplete.exception.code, "cohort_incomplete")
        self.assertFalse(self.vault.cohort_receipt_path().exists())

        for spec in self.specs[1:]:
            receipt = self.vault.acquire(spec, transport, byte_budget=spec.expected_bytes)
            self.assertTrue(receipt["verified"])
            self.assertFalse(receipt["queryable"])
            self.assertFalse(receipt["backup_verified"])
            self.assertTrue(receipt["rights"]["attribution_required"])
        cohort = self.vault.seal_cohort()
        self.assertEqual(cohort["member_count"], 6)
        self.assertTrue(cohort["atomic_six_of_six_closure"])
        self.assertFalse(cohort["extraction_eligible"])
        self.assertEqual(self.vault.verified_cohort(deep=True), cohort)

    def test_redirect_and_bad_resume_range_fail_closed_and_quarantine(self):
        spec = self.specs[0]
        redirect = FixtureTransport(self.data, final_url="fixture://elsewhere")
        with self.assertRaises(WiktionaryAcquisitionError) as drift:
            self.vault.acquire(spec, redirect, byte_budget=7)
        self.assertEqual(drift.exception.code, "redirect_or_url_drift")
        self.assertFalse(self.vault.partial_path(spec).exists())
        self.assertTrue(any(self.vault.quarantine.iterdir()))

        second_state = self.state / "range"
        second_state.mkdir()
        vault = WiktionaryStreamingVault(
            second_state, self.specs, chunk_bytes=7, create=True
        )
        partial = vault.acquire(spec, FixtureTransport(self.data), byte_budget=7)
        self.assertFalse(partial["verified"])
        bad_range = FixtureTransport(self.data, content_range="bytes 0-1/2")
        with self.assertRaises(WiktionaryAcquisitionError) as denied:
            vault.acquire(spec, bad_range, byte_budget=7)
        self.assertEqual(denied.exception.code, "resume_range_invalid")
        self.assertFalse(vault.partial_path(spec).exists())
        self.assertTrue(any(vault.quarantine.iterdir()))

    def test_object_tamper_is_rejected_by_deep_verification(self):
        spec = self.specs[0]
        receipt = self.vault.acquire(
            spec, FixtureTransport(self.data), byte_budget=spec.expected_bytes
        )
        object_path = self.vault.object_path(receipt["local_sha256"])
        with object_path.open("r+b") as stream:
            stream.seek(0)
            stream.write(b"X")
            stream.flush()
        with self.assertRaises(WiktionaryAcquisitionError) as tampered:
            self.vault.verified_member(spec, deep=True)
        self.assertEqual(tampered.exception.code, "object_integrity_failed")


if __name__ == "__main__":
    unittest.main()
