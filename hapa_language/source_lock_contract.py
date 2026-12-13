"""Offline lexical lock primitives ported from the native source-lock work.

The expected digest must come from the caller's independently pinned catalog.
A successful check proves correspondence with that pin, not source licensing
or authority to acquire or publish anything.
"""

import hashlib
import re
from typing import Any, Mapping, Sequence

from .events import canonical_json

_SHA256 = re.compile(r"[0-9a-f]{64}")


class SourceLockError(ValueError):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


def manifest_digest(value: Mapping[str, Any]) -> str:
    """Hash the canonical JSON object without its self-describing digest."""
    basis = dict(value)
    basis.pop("manifest_sha256", None)
    return hashlib.sha256(canonical_json(basis).encode("utf-8")).hexdigest()


def verify_source_lock(
    value: Any,
    fields: Sequence[str],
    expected_digests: Mapping[str, str],
) -> None:
    """Check exact top-level fields, known lock identity, and pinned digest."""
    if not isinstance(value, Mapping) or set(value) != set(fields):
        raise SourceLockError("source_lock_fields", "source-lock fields are not closed")
    lock_id = value.get("lock_id")
    if not isinstance(lock_id, str) or lock_id not in expected_digests:
        raise SourceLockError("source_lock_identity", "source-lock identity is not recognized")
    supplied = value.get("manifest_sha256")
    if not isinstance(supplied, str) or _SHA256.fullmatch(supplied) is None:
        raise SourceLockError("source_lock_digest", "source-lock digest is invalid")
    if supplied != expected_digests[lock_id] or supplied != manifest_digest(value):
        raise SourceLockError("source_lock_digest", "source-lock digest does not match the pin")
