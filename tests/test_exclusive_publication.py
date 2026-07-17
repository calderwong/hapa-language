import os
import tempfile
import unittest
from pathlib import Path

from hapa_language.exclusive_publication import (
    confirm_recoverable_publication,
    inspect_recoverable_publication,
)


class PublicationFailure(RuntimeError):
    def __init__(self, code, message):
        super().__init__(message)
        self.code = code


def fail(code, message):
    raise PublicationFailure(code, message)


class ExclusivePublicationTests(unittest.TestCase):
    def test_exact_crash_alias_is_confirmed_and_preserved(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            target = root / "receipt.json"
            target.write_bytes(b'{"value":1}\n')
            os.chmod(target, 0o600)
            alias = root / (".receipt-stage-" + "a" * 32)
            os.link(str(target), str(alias), follow_symlinks=False)

            publication = inspect_recoverable_publication(
                target,
                stage_prefix=".receipt-stage-",
                maximum_bytes=1024,
                fail=fail,
                unsafe_code="unsafe",
                tamper_code="tampered",
                oversize_code="oversize",
            )
            confirm_recoverable_publication(
                publication,
                stage_prefix=".receipt-stage-",
                fail=fail,
                unsafe_code="unsafe",
                tamper_code="tampered",
            )

            self.assertEqual(target.read_bytes(), b'{"value":1}\n')
            self.assertEqual(alias.read_bytes(), target.read_bytes())
            self.assertEqual(target.stat().st_nlink, 2)

    def test_final_transition_alias_replacement_is_never_deleted(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            target = root / "receipt.json"
            target.write_bytes(b'{"value":1}\n')
            os.chmod(target, 0o600)
            alias = root / (".receipt-stage-" + "b" * 32)
            os.link(str(target), str(alias), follow_symlinks=False)
            publication = inspect_recoverable_publication(
                target,
                stage_prefix=".receipt-stage-",
                maximum_bytes=1024,
                fail=fail,
                unsafe_code="unsafe",
                tamper_code="tampered",
                oversize_code="oversize",
            )

            survivor = root / "attempt-owned-survivor"
            os.replace(str(alias), str(survivor))
            alias.write_bytes(b"unrelated replacement")
            os.chmod(alias, 0o600)

            with self.assertRaises(PublicationFailure) as blocked:
                confirm_recoverable_publication(
                    publication,
                    stage_prefix=".receipt-stage-",
                    fail=fail,
                    unsafe_code="unsafe",
                    tamper_code="tampered",
                )
            self.assertEqual(blocked.exception.code, "tampered")
            self.assertEqual(alias.read_bytes(), b"unrelated replacement")
            self.assertEqual(survivor.read_bytes(), b'{"value":1}\n')
            self.assertEqual(target.read_bytes(), b'{"value":1}\n')


if __name__ == "__main__":
    unittest.main()
