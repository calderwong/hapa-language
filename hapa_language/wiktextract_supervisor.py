"""Trusted package-owned supervision for one isolated Wiktextract process tree.

``RLIMIT_AS`` is not enforceable on macOS.  This module therefore uses the
native ``libproc`` interfaces to enumerate every descendant and sum resident
bytes.  It also accounts every file beneath caller-owned empty output roots.
The supervised command is always placed in a new process group so a breach can
stop and terminate the complete tree without signalling the invoking shell.

This application-package module is release-bound with the launcher.  The
checkout retains a non-executable reference artifact only; no checkout-owned
module is imported to supervise extraction.  This remains a fixture execution
primitive, not evidence that a production Wiktionary dump fits the same
envelope.
"""

from __future__ import annotations

import ctypes
import errno
import os
from pathlib import Path
import signal
import stat
import subprocess
import sys
import time
from dataclasses import dataclass
from typing import Callable, Dict, Mapping, Optional, Sequence, Set, Tuple


PROC_PIDTASKINFO = 4
MAX_CHILDREN_PER_PROCESS = 16_384
TERMINATION_GRACE_SECONDS = 1.0


class SupervisionError(RuntimeError):
    """The resource monitor cannot establish a trustworthy observation."""


class _ProcTaskInfo(ctypes.Structure):
    _fields_ = [
        ("virtual_size", ctypes.c_uint64),
        ("resident_size", ctypes.c_uint64),
        ("total_user", ctypes.c_uint64),
        ("total_system", ctypes.c_uint64),
        ("threads_user", ctypes.c_uint64),
        ("threads_system", ctypes.c_uint64),
        ("policy", ctypes.c_int32),
        ("faults", ctypes.c_int32),
        ("pageins", ctypes.c_int32),
        ("cow_faults", ctypes.c_int32),
        ("messages_sent", ctypes.c_int32),
        ("messages_received", ctypes.c_int32),
        ("syscalls_mach", ctypes.c_int32),
        ("syscalls_unix", ctypes.c_int32),
        ("context_switches", ctypes.c_int32),
        ("thread_count", ctypes.c_int32),
        ("running_thread_count", ctypes.c_int32),
        ("priority", ctypes.c_int32),
    ]


@dataclass(frozen=True)
class ProcessTreeSample:
    resident_bytes: int
    process_count: int
    pids: Tuple[int, ...]


@dataclass(frozen=True)
class SupervisionResult:
    outcome: str
    failure_code: Optional[str]
    extractor_returncode: int
    peak_process_tree_rss_bytes: int
    peak_process_count: int
    peak_output_bytes: int
    sample_count: int
    elapsed_ms: int
    termination_triggered: bool
    recursively_observed_pids: Tuple[int, ...]


class MacOSProcessTreeSampler:
    """Read descendant identities and RSS without launching observer processes."""

    backend = "macos_libproc_proc_listchildpids_proc_pidinfo"

    def __init__(self) -> None:
        if sys.platform != "darwin":
            raise SupervisionError("macos_libproc_required")
        try:
            library = ctypes.CDLL("/usr/lib/libproc.dylib", use_errno=True)
        except OSError as exc:
            raise SupervisionError("macos_libproc_unavailable") from exc
        library.proc_listchildpids.argtypes = [
            ctypes.c_int,
            ctypes.c_void_p,
            ctypes.c_int,
        ]
        library.proc_listchildpids.restype = ctypes.c_int
        library.proc_pidinfo.argtypes = [
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_uint64,
            ctypes.c_void_p,
            ctypes.c_int,
        ]
        library.proc_pidinfo.restype = ctypes.c_int
        self._library = library

    def _children(self, pid: int) -> Tuple[int, ...]:
        child_array = (ctypes.c_int * MAX_CHILDREN_PER_PROCESS)()
        ctypes.set_errno(0)
        count = self._library.proc_listchildpids(
            pid, child_array, ctypes.sizeof(child_array)
        )
        if count < 0:
            error = ctypes.get_errno()
            if error in (errno.ESRCH, errno.ENOENT):
                return ()
            raise SupervisionError("macos_child_enumeration_failed")
        if count >= MAX_CHILDREN_PER_PROCESS:
            raise SupervisionError("macos_child_enumeration_capacity_exceeded")
        return tuple(value for value in child_array[:count] if value > 0)

    def _rss(self, pid: int) -> Optional[int]:
        task = _ProcTaskInfo()
        ctypes.set_errno(0)
        returned = self._library.proc_pidinfo(
            pid,
            PROC_PIDTASKINFO,
            0,
            ctypes.byref(task),
            ctypes.sizeof(task),
        )
        if returned == ctypes.sizeof(task):
            return int(task.resident_size)
        error = ctypes.get_errno()
        if returned <= 0 and error in (errno.ESRCH, errno.ENOENT, 0):
            return None
        raise SupervisionError("macos_process_rss_observation_failed")

    def sample(self, root_pid: int) -> ProcessTreeSample:
        pending = [root_pid]
        observed: Set[int] = set()
        resident_bytes = 0
        root_observed = False
        while pending:
            pid = pending.pop()
            if pid in observed:
                continue
            observed.add(pid)
            # Enumerate first.  A short-lived process may then disappear before
            # the RSS read; that process contributes no reusable live memory.
            pending.extend(self._children(pid))
            rss = self._rss(pid)
            if rss is None:
                continue
            if pid == root_pid:
                root_observed = True
            resident_bytes += rss
        if not root_observed:
            raise SupervisionError("supervised_root_process_unobservable")
        pids = tuple(sorted(pid for pid in observed if self._rss(pid) is not None))
        return ProcessTreeSample(
            resident_bytes=resident_bytes,
            process_count=len(pids),
            pids=pids,
        )


def _validate_watch_roots(watch_roots: Sequence[Path]) -> Tuple[Path, ...]:
    roots = tuple(Path(root) for root in watch_roots)
    if not roots:
        raise SupervisionError("output_watch_roots_required")
    resolved = []
    for root in roots:
        if not root.is_absolute() or not root.is_dir() or root.is_symlink():
            raise SupervisionError("output_watch_root_unsafe")
        exact = root.resolve()
        if exact != root:
            raise SupervisionError("output_watch_root_must_be_canonical")
        resolved.append(exact)
    if len(set(resolved)) != len(resolved):
        raise SupervisionError("output_watch_roots_overlap")
    for index, root in enumerate(resolved):
        for other in resolved[index + 1 :]:
            if root in other.parents or other in root.parents:
                raise SupervisionError("output_watch_roots_overlap")
    return tuple(resolved)


def output_bytes(watch_roots: Sequence[Path]) -> int:
    """Return aggregate regular-file bytes and reject unsafe output nodes."""

    roots = _validate_watch_roots(watch_roots)
    total = 0
    for root in roots:
        pending = [root]
        while pending:
            directory = pending.pop()
            try:
                entries = tuple(os.scandir(str(directory)))
            except FileNotFoundError as exc:
                raise SupervisionError("output_watch_root_disappeared") from exc
            except OSError as exc:
                raise SupervisionError("output_tree_unobservable") from exc
            for entry in entries:
                try:
                    metadata = entry.stat(follow_symlinks=False)
                except FileNotFoundError:
                    # Atomic temporary-file replacement can disappear between
                    # scandir and lstat.  The next bounded poll observes it.
                    continue
                mode = metadata.st_mode
                if stat.S_ISREG(mode):
                    total += int(metadata.st_size)
                elif stat.S_ISDIR(mode):
                    pending.append(Path(entry.path))
                else:
                    raise SupervisionError("output_tree_contains_unsafe_node")
    return total


def _signal_pid(pid: int, signum: int) -> None:
    try:
        os.kill(pid, signum)
    except ProcessLookupError:
        return
    except PermissionError as exc:
        raise SupervisionError("process_tree_signal_denied") from exc


def _signal_group(root_pid: int, signum: int) -> None:
    try:
        os.killpg(root_pid, signum)
    except ProcessLookupError:
        return
    except PermissionError as exc:
        raise SupervisionError("process_group_signal_denied") from exc


def _terminate_tree(
    process: subprocess.Popen,
    sampler: MacOSProcessTreeSampler,
    observed_pids: Set[int],
) -> None:
    """Freeze, terminate, then kill the isolated group and known descendants."""

    if process.poll() is not None:
        return
    latest: Set[int] = set()
    targets = set(observed_pids) | {process.pid}
    try:
        latest.update(sampler.sample(process.pid).pids)
    except SupervisionError:
        # We already retain every PID from successful samples.  Continue with
        # that set and the independently isolated process group.
        pass
    targets.update(latest)
    # Freeze first so a recursively observed process cannot fork or change
    # identity between the final observation and the terminal signal.
    try:
        _signal_group(process.pid, signal.SIGSTOP)
    except SupervisionError:
        pass
    for pid in sorted(targets):
        try:
            _signal_pid(pid, signal.SIGSTOP)
        except SupervisionError:
            pass
    for pid in sorted(targets, reverse=True):
        try:
            _signal_pid(pid, signal.SIGKILL)
        except SupervisionError:
            pass
    try:
        _signal_group(process.pid, signal.SIGKILL)
    except SupervisionError:
        pass
    if process.poll() is None:
        try:
            process.kill()
        except ProcessLookupError:
            pass
    try:
        process.wait(timeout=TERMINATION_GRACE_SECONDS)
    except subprocess.TimeoutExpired as exc:
        raise SupervisionError("process_tree_termination_unconfirmed") from exc


def supervise(
    command: Sequence[str],
    *,
    environment: Mapping[str, str],
    working_directory: Path,
    watch_roots: Sequence[Path],
    process_tree_rss_limit_bytes: int,
    aggregate_output_limit_bytes: int,
    wall_deadline_seconds: float,
    poll_interval_seconds: float,
    stdout,
    stderr,
    child_setup: Optional[Callable[[], None]] = None,
    sampler: Optional[MacOSProcessTreeSampler] = None,
) -> SupervisionResult:
    """Run one command under a closed RSS/output/deadline envelope."""

    if (
        not command
        or not Path(command[0]).is_absolute()
        or process_tree_rss_limit_bytes <= 0
        or aggregate_output_limit_bytes <= 0
        or wall_deadline_seconds <= 0
        or poll_interval_seconds <= 0
        or poll_interval_seconds > wall_deadline_seconds
    ):
        raise SupervisionError("supervision_contract_invalid")
    cwd = Path(working_directory)
    if not cwd.is_absolute() or not cwd.is_dir() or cwd.is_symlink():
        raise SupervisionError("supervision_working_directory_unsafe")
    if cwd.resolve() != cwd:
        raise SupervisionError("supervision_working_directory_unsafe")
    roots = _validate_watch_roots(watch_roots)
    observer = sampler or MacOSProcessTreeSampler()
    started = time.monotonic()
    process = subprocess.Popen(
        list(command),
        shell=False,
        cwd=str(cwd),
        env=dict(environment),
        stdin=subprocess.DEVNULL,
        stdout=stdout,
        stderr=stderr,
        start_new_session=True,
        preexec_fn=child_setup,
        close_fds=True,
    )
    peak_rss = 0
    peak_processes = 0
    peak_output = 0
    samples = 0
    observed_pids: Set[int] = {process.pid}
    failure_code: Optional[str] = None
    termination_triggered = False

    while True:
        returncode = process.poll()
        elapsed = time.monotonic() - started
        try:
            current_output = output_bytes(roots)
        except SupervisionError:
            failure_code = "output_accounting_unavailable"
            break
        peak_output = max(peak_output, current_output)
        if current_output > aggregate_output_limit_bytes:
            failure_code = "aggregate_output_limit_exceeded"
            break
        if returncode is not None:
            break
        try:
            sample = observer.sample(process.pid)
        except SupervisionError:
            # Native observation can lose a process between enumeration and
            # inspection.  Give that already-running process one bounded poll
            # interval to finish before treating observation loss as a breach.
            try:
                returncode = process.wait(timeout=poll_interval_seconds)
            except subprocess.TimeoutExpired:
                failure_code = "process_tree_observation_unavailable"
                break
            else:
                break
        samples += 1
        observed_pids.update(sample.pids)
        peak_rss = max(peak_rss, sample.resident_bytes)
        peak_processes = max(peak_processes, sample.process_count)
        if sample.resident_bytes > process_tree_rss_limit_bytes:
            failure_code = "process_tree_rss_limit_exceeded"
            break
        if elapsed >= wall_deadline_seconds:
            failure_code = "wall_deadline_exceeded"
            break
        time.sleep(min(poll_interval_seconds, max(0.0, wall_deadline_seconds - elapsed)))

    if failure_code is not None and process.poll() is None:
        termination_triggered = True
        _terminate_tree(process, observer, observed_pids)
    returncode = process.wait()
    try:
        peak_output = max(peak_output, output_bytes(roots))
    except SupervisionError:
        failure_code = failure_code or "output_accounting_unavailable"
    if failure_code is None and returncode != 0:
        failure_code = "extractor_exit_nonzero"
    elapsed_ms = max(0, int((time.monotonic() - started) * 1000))
    return SupervisionResult(
        outcome="success" if failure_code is None else "failed",
        failure_code=failure_code,
        extractor_returncode=int(returncode),
        peak_process_tree_rss_bytes=peak_rss,
        peak_process_count=peak_processes,
        peak_output_bytes=peak_output,
        sample_count=samples,
        elapsed_ms=elapsed_ms,
        termination_triggered=termination_triggered,
        recursively_observed_pids=tuple(sorted(observed_pids)),
    )
