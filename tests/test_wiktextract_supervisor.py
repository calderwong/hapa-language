import importlib.util
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest


ROOT = Path(__file__).resolve().parents[1]
HARNESS = ROOT / "toolchain" / "wiktextract" / "harness"
PROBE = (
    ROOT
    / "toolchain"
    / "wiktextract"
    / "fixtures"
    / "adversarial"
    / "supervisor-probe.py"
)
SPEC = importlib.util.spec_from_file_location(
    "wiktextract_supervisor", HARNESS / "supervisor.py"
)
assert SPEC is not None and SPEC.loader is not None
SUPERVISOR = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = SUPERVISOR
PREVIOUS_DONT_WRITE_BYTECODE = sys.dont_write_bytecode
try:
    sys.dont_write_bytecode = True
    SPEC.loader.exec_module(SUPERVISOR)
finally:
    sys.dont_write_bytecode = PREVIOUS_DONT_WRITE_BYTECODE


@unittest.skipUnless(sys.platform == "darwin", "locked supervisor targets macOS")
class WiktextractSupervisorTests(unittest.TestCase):
    def _run(self, command, output, **overrides):
        parameters = {
            "environment": {
                "PATH": str(Path(sys.executable).parent),
                "LANG": "C.UTF-8",
                "LC_ALL": "C.UTF-8",
                "TZ": "UTC",
                "PYTHONHASHSEED": "0",
            },
            "watch_roots": (output,),
            "working_directory": output,
            "process_tree_rss_limit_bytes": 512 * 1024 * 1024,
            "aggregate_output_limit_bytes": 8 * 1024 * 1024,
            "wall_deadline_seconds": 5.0,
            "poll_interval_seconds": 0.01,
            "stdout": subprocess.DEVNULL,
            "stderr": subprocess.DEVNULL,
        }
        parameters.update(overrides)
        return SUPERVISOR.supervise(command, **parameters)

    def test_success_observes_isolated_process(self):
        with tempfile.TemporaryDirectory(dir=ROOT) as temporary:
            output = Path(temporary).resolve()
            target = output / "bounded.txt"
            result = self._run(
                [sys.executable, str(PROBE), "success", str(target)], output
            )
            self.assertEqual(result.outcome, "success")
            self.assertIsNone(result.failure_code)
            self.assertGreaterEqual(result.sample_count, 1)
            self.assertGreaterEqual(result.peak_process_count, 1)
            self.assertEqual(target.read_bytes(), b"bounded\n")

    def test_twenty_immediate_successes_do_not_hit_exit_observation_race(self):
        for iteration in range(20):
            with self.subTest(iteration=iteration):
                with tempfile.TemporaryDirectory(dir=ROOT) as temporary:
                    output = Path(temporary).resolve()
                    result = self._run(
                        [sys.executable, "-c", "pass"],
                        output,
                        poll_interval_seconds=0.002,
                    )
                    self.assertEqual(result.outcome, "success")
                    self.assertIsNone(result.failure_code)

    def test_recursive_child_rss_breach_terminates_escaped_child(self):
        with tempfile.TemporaryDirectory(dir=ROOT) as temporary:
            root = Path(temporary).resolve()
            output = root / "output"
            output.mkdir()
            child_pid_file = root / "child.pid"
            child_ready_file = root / "child-ready.pid"
            result = self._run(
                [
                    sys.executable,
                    str(PROBE),
                    "memory-parent",
                    str(96 * 1024 * 1024),
                    str(child_ready_file),
                    str(child_pid_file),
                ],
                output,
                process_tree_rss_limit_bytes=64 * 1024 * 1024,
            )
            self.assertEqual(result.failure_code, "process_tree_rss_limit_exceeded")
            self.assertTrue(result.termination_triggered)
            self.assertGreaterEqual(result.peak_process_count, 2)
            child_pid = int(child_pid_file.read_text())
            sampler = SUPERVISOR.MacOSProcessTreeSampler()
            deadline = time.monotonic() + 2
            while sampler._rss(child_pid) is not None and time.monotonic() < deadline:
                time.sleep(0.02)
            self.assertIsNone(sampler._rss(child_pid))

    def test_aggregate_output_breach_terminates_and_is_typed(self):
        with tempfile.TemporaryDirectory(dir=ROOT) as temporary:
            output = Path(temporary).resolve()
            target = output / "overflow.bin"
            result = self._run(
                [sys.executable, str(PROBE), "output", str(target)],
                output,
                aggregate_output_limit_bytes=128 * 1024,
            )
            self.assertEqual(result.failure_code, "aggregate_output_limit_exceeded")
            self.assertTrue(result.termination_triggered)
            self.assertGreater(result.peak_output_bytes, 128 * 1024)

    def test_wall_deadline_breach_terminates_and_is_typed(self):
        with tempfile.TemporaryDirectory(dir=ROOT) as temporary:
            output = Path(temporary).resolve()
            result = self._run(
                [sys.executable, str(PROBE), "deadline"],
                output,
                wall_deadline_seconds=0.15,
            )
            self.assertEqual(result.failure_code, "wall_deadline_exceeded")
            self.assertTrue(result.termination_triggered)
            self.assertLess(result.elapsed_ms, 2500)

    def test_output_accounting_rejects_symlink_and_overlapping_roots(self):
        with tempfile.TemporaryDirectory(dir=ROOT) as temporary:
            root = Path(temporary).resolve()
            (root / "unsafe").symlink_to(PROBE)
            with self.assertRaises(SUPERVISOR.SupervisionError):
                SUPERVISOR.output_bytes((root,))
            nested = root / "nested"
            nested.mkdir()
            with self.assertRaises(SUPERVISOR.SupervisionError):
                SUPERVISOR.output_bytes((root, nested))


if __name__ == "__main__":
    unittest.main()
