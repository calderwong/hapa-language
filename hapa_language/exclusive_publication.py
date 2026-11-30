"""Crash recovery for no-replace hard-link publications.

Writers publish an already-fsynced private stage with ``link(2)`` so an
existing destination is never overwritten.  A process can stop after the
destination link is durable but before the stage link is removed.  This module
recognizes only that exact two-name state.  It never treats an arbitrary hard
link as operation ownership.
"""

from __future__ import annotations

import os
import re
import stat
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Optional, Tuple


Failure = Callable[[str, str], None]


@dataclass(frozen=True)
class RecoverablePublication:
    """One opened publication and its optional exact same-parent stage alias."""

    path: Path
    identity: Tuple[int, int]
    alias: Optional[Path]
    raw: bytes


def _fail_with(fail: Failure, code: str, message: str) -> None:
    fail(code, message)
    raise AssertionError("publication failure callback returned")


def _signature(details: os.stat_result) -> Tuple[int, int, int, int, int, int]:
    return (
        int(details.st_dev),
        int(details.st_ino),
        int(details.st_size),
        int(details.st_nlink),
        int(getattr(details, "st_mtime_ns", int(details.st_mtime * 1e9))),
        int(getattr(details, "st_ctime_ns", int(details.st_ctime * 1e9))),
    )


def _require_private_regular(
    details: os.stat_result,
    *,
    fail: Failure,
    unsafe_code: str,
) -> None:
    if (
        not stat.S_ISREG(details.st_mode)
        or stat.S_IMODE(details.st_mode) != 0o600
        or (hasattr(os, "geteuid") and details.st_uid != os.geteuid())
    ):
        _fail_with(
            fail,
            unsafe_code,
            "published control file must be an owner-private regular file",
        )


def _exact_alias(
    path: Path,
    details: os.stat_result,
    *,
    stage_prefix: str,
    fail: Failure,
    tamper_code: str,
) -> Optional[Path]:
    links = int(details.st_nlink)
    if links == 1:
        return None
    if links != 2:
        _fail_with(
            fail,
            tamper_code,
            "published control file has an unrecognized hard-link count",
        )
    suffix = re.compile(re.escape(stage_prefix) + r"[0-9a-f]{32}\Z")
    identity = (int(details.st_dev), int(details.st_ino))
    aliases = []
    try:
        entries = list(os.scandir(path.parent))
    except OSError:
        _fail_with(
            fail,
            tamper_code,
            "published control file aliases cannot be enumerated",
        )
    for entry in entries:
        try:
            observed = entry.stat(follow_symlinks=False)
        except OSError:
            _fail_with(
                fail,
                tamper_code,
                "published control file alias identity cannot be measured",
            )
        if (int(observed.st_dev), int(observed.st_ino)) == identity:
            aliases.append((entry.name, observed))
    names = {name for name, _observed in aliases}
    staged = [name for name in names if suffix.fullmatch(name) is not None]
    if (
        len(aliases) != 2
        or len(names) != 2
        or path.name not in names
        or len(staged) != 1
    ):
        _fail_with(
            fail,
            tamper_code,
            "published control file does not have one exact same-parent stage alias",
        )
    for _name, observed in aliases:
        _require_private_regular(
            observed,
            fail=fail,
            unsafe_code=tamper_code,
        )
        if int(observed.st_nlink) != 2:
            _fail_with(
                fail,
                tamper_code,
                "published control file alias count changed during inspection",
            )
    return path.parent / staged[0]


def inspect_recoverable_publication(
    path: Path,
    *,
    stage_prefix: str,
    maximum_bytes: int,
    fail: Failure,
    unsafe_code: str,
    tamper_code: str,
    oversize_code: str,
) -> RecoverablePublication:
    """Read a one-link publication or inspect its exact two-link crash state.

    The caller must validate that ``raw`` is the canonical closed content it
    expects, then call :func:`confirm_recoverable_publication`.  Recovery never
    removes an alias name: a same-user name replacement between a final stat
    and unlink cannot therefore delete unrelated bytes.
    """

    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_CLOEXEC", 0)
    try:
        descriptor = os.open(str(path), flags)
    except OSError:
        _fail_with(fail, unsafe_code, "published control file is unsafe or unavailable")
    try:
        before = os.fstat(descriptor)
        try:
            named = path.lstat()
        except OSError:
            _fail_with(fail, unsafe_code, "published control file name is unavailable")
        _require_private_regular(before, fail=fail, unsafe_code=unsafe_code)
        if (
            stat.S_ISLNK(named.st_mode)
            or (int(before.st_dev), int(before.st_ino))
            != (int(named.st_dev), int(named.st_ino))
        ):
            _fail_with(fail, unsafe_code, "published control file identity changed")
        alias = _exact_alias(
            path,
            before,
            stage_prefix=stage_prefix,
            fail=fail,
            tamper_code=tamper_code,
        )
        raw = bytearray()
        while True:
            remaining = maximum_bytes + 1 - len(raw)
            if remaining <= 0:
                _fail_with(fail, oversize_code, "published control file exceeds its byte ceiling")
            chunk = os.read(descriptor, min(1024 * 1024, remaining))
            if not chunk:
                break
            raw.extend(chunk)
            if len(raw) > maximum_bytes:
                _fail_with(fail, oversize_code, "published control file exceeds its byte ceiling")
        after = os.fstat(descriptor)
        if _signature(before) != _signature(after) or len(raw) != int(before.st_size):
            _fail_with(fail, tamper_code, "published control file changed while read")
        return RecoverablePublication(
            path=path,
            identity=(int(before.st_dev), int(before.st_ino)),
            alias=alias,
            raw=bytes(raw),
        )
    finally:
        os.close(descriptor)


def confirm_recoverable_publication(
    publication: RecoverablePublication,
    *,
    stage_prefix: str,
    fail: Failure,
    unsafe_code: str,
    tamper_code: str,
) -> None:
    """Revalidate an exact publication without mutating either durable name.

    An exact crash alias is intentionally retained.  Future stages use random
    names, while deleting a conditionally inspected name would introduce an
    unavoidable final stat-to-unlink race against another same-user process.
    """

    if publication.alias is None:
        return
    try:
        current = publication.path.lstat()
    except OSError:
        _fail_with(fail, unsafe_code, "published control file disappeared during recovery")
    _require_private_regular(current, fail=fail, unsafe_code=unsafe_code)
    if (int(current.st_dev), int(current.st_ino)) != publication.identity:
        _fail_with(fail, tamper_code, "published control file identity changed during recovery")
    alias = _exact_alias(
        publication.path,
        current,
        stage_prefix=stage_prefix,
        fail=fail,
        tamper_code=tamper_code,
    )
    if alias != publication.alias:
        _fail_with(fail, tamper_code, "published control file stage alias changed during recovery")
    try:
        alias_details = alias.lstat()
        final = publication.path.lstat()
    except OSError:
        _fail_with(fail, tamper_code, "published control file alias state changed")
    _require_private_regular(final, fail=fail, unsafe_code=unsafe_code)
    _require_private_regular(alias_details, fail=fail, unsafe_code=tamper_code)
    if (
        (int(final.st_dev), int(final.st_ino)) != publication.identity
        or (int(alias_details.st_dev), int(alias_details.st_ino))
        != publication.identity
        or int(final.st_nlink) != 2
        or int(alias_details.st_nlink) != 2
    ):
        _fail_with(
            fail,
            tamper_code,
            "published control file alias identity changed during final confirmation",
        )


__all__ = [
    "RecoverablePublication",
    "confirm_recoverable_publication",
    "inspect_recoverable_publication",
]
