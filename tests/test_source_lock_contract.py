import unittest

from hapa_language.source_lock_contract import (
    SourceLockError,
    manifest_digest,
    verify_source_lock,
)


class SourceLockContractTests(unittest.TestCase):
    def setUp(self):
        self.lock = {"lock_id": "fixture-lexicon", "source": {"language": "eo", "count": 3}}
        self.lock["manifest_sha256"] = manifest_digest(self.lock)
        self.fields = tuple(self.lock)
        self.pins = {"fixture-lexicon": self.lock["manifest_sha256"]}

    def assert_invalid(self, value, code):
        with self.assertRaises(SourceLockError) as ctx:
            verify_source_lock(value, self.fields, self.pins)
        self.assertEqual(ctx.exception.code, code)

    def test_canonical_order_and_digest_field(self):
        verify_source_lock(dict(reversed(list(self.lock.items()))), self.fields, self.pins)
        self.assertEqual(manifest_digest(dict(self.lock, manifest_sha256=None)), self.pins["fixture-lexicon"])

    def test_unknown_and_missing_fields(self):
        self.assert_invalid(dict(self.lock, other=True), "source_lock_fields")
        self.assert_invalid({"lock_id": "fixture-lexicon"}, "source_lock_fields")

    def test_unpinned_self_hash_does_not_pass(self):
        changed = dict(self.lock, source={"language": "eo", "count": 4})
        self.assert_invalid(changed, "source_lock_digest")
        changed["manifest_sha256"] = manifest_digest(changed)
        self.assert_invalid(changed, "source_lock_digest")

    def test_bad_identity_and_digest_type(self):
        self.assert_invalid(dict(self.lock, lock_id="unregistered"), "source_lock_identity")
        self.assert_invalid(dict(self.lock, manifest_sha256=1), "source_lock_digest")
