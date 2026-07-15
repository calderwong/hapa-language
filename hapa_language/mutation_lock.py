"""Small cross-process lock for serializing local state mutations.

The helper is intentionally not wired into ``HapaLanguageService._mutate`` yet.
It is an isolated, tested primitive for the integration pass that will put the
read/version-check/append/projection transaction behind one process-wide lock.
"""

from __future__ import annotations

import errno
import fcntl
import os
from pathlib import Path
import stat
import time
from typing import Optional, Union


class MutationLockError(RuntimeError):
    """The lock path is unsafe or cannot be acquired."""


class MutationLockTimeout(MutationLockError):
    """Another process held the mutation lock past the configured deadline."""


class CrossProcessMutationLock:
    """Advisory exclusive lock over one regular, owner-only local file."""

    def __init__(
        self,
        path: Union[str, Path],
        *,
        timeout_seconds: float = 5.0,
        poll_seconds: float = 0.01,
    ) -> None:
        if timeout_seconds < 0:
            raise ValueError("timeout_seconds must be non-negative")
        if poll_seconds <= 0:
            raise ValueError("poll_seconds must be positive")
        self.path = Path(path)
        self.timeout_seconds = float(timeout_seconds)
        self.poll_seconds = float(poll_seconds)
        self._fd: Optional[int] = None

    def _open(self) -> int:
        if not self.path.parent.is_dir():
            raise MutationLockError("mutation lock parent directory does not exist")
        flags = os.O_CREAT | os.O_RDWR
        if hasattr(os, "O_CLOEXEC"):
            flags |= os.O_CLOEXEC
        if hasattr(os, "O_NOFOLLOW"):
            flags |= os.O_NOFOLLOW
        try:
            fd = os.open(str(self.path), flags, 0o600)
        except OSError as exc:
            if exc.errno == errno.ELOOP:
                raise MutationLockError("mutation lock path must not be a symlink") from exc
            raise MutationLockError("could not open mutation lock") from exc
        try:
            metadata = os.fstat(fd)
            if not stat.S_ISREG(metadata.st_mode):
                raise MutationLockError("mutation lock path must be a regular file")
            if metadata.st_uid != os.getuid():
                raise MutationLockError("mutation lock file must be owned by the current user")
            os.fchmod(fd, 0o600)
            return fd
        except Exception:
            os.close(fd)
            raise

    def acquire(self) -> "CrossProcessMutationLock":
        if self._fd is not None:
            raise MutationLockError("mutation lock instance is already acquired")
        fd = self._open()
        deadline = time.monotonic() + self.timeout_seconds
        while True:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                self._fd = fd
                return self
            except BlockingIOError:
                if time.monotonic() >= deadline:
                    os.close(fd)
                    raise MutationLockTimeout("timed out waiting for the mutation lock")
                time.sleep(min(self.poll_seconds, max(0.0, deadline - time.monotonic())))
            except Exception:
                os.close(fd)
                raise

    def release(self) -> None:
        fd = self._fd
        if fd is None:
            return
        self._fd = None
        try:
            fcntl.flock(fd, fcntl.LOCK_UN)
        finally:
            os.close(fd)

    def __enter__(self) -> "CrossProcessMutationLock":
        return self.acquire()

    def __exit__(self, exc_type, exc, traceback) -> None:
        self.release()


__all__ = ["CrossProcessMutationLock", "MutationLockError", "MutationLockTimeout"]
