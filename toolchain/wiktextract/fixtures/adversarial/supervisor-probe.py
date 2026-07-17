#!/usr/bin/env python3
"""Closed adversarial process used only to verify the fixture supervisor."""

import os
from pathlib import Path
import subprocess
import sys
import time


def main() -> int:
    mode = sys.argv[1]
    if mode == "memory-child":
        allocation = bytearray(int(sys.argv[2]))
        allocation[::4096] = b"x" * len(allocation[::4096])
        Path(sys.argv[3]).write_text(str(os.getpid()), encoding="ascii")
        time.sleep(30)
        return len(allocation) == 0
    if mode == "memory-parent":
        child = subprocess.Popen(
            [
                sys.executable,
                __file__,
                "memory-child",
                sys.argv[2],
                sys.argv[3],
            ],
            start_new_session=True,
        )
        Path(sys.argv[4]).write_text(str(child.pid), encoding="ascii")
        time.sleep(30)
        return 0
    if mode == "output":
        target = Path(sys.argv[2])
        with target.open("wb") as handle:
            for _ in range(64):
                handle.write(b"x" * 65_536)
                handle.flush()
                os.fsync(handle.fileno())
                time.sleep(0.005)
        time.sleep(30)
        return 0
    if mode == "deadline":
        time.sleep(30)
        return 0
    if mode == "success":
        Path(sys.argv[2]).write_bytes(b"bounded\n")
        return 0
    raise SystemExit("unknown probe mode")


if __name__ == "__main__":
    raise SystemExit(main())
