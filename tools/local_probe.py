"""Hold the local lease until the probe and all its descendants have exited."""

import ctypes
import os
import subprocess
import sys

PR_SET_CHILD_SUBREAPER = 36  # Linux prctl(2)


def run() -> int:
    # This process owns only the probe tree. Even detached grandchildren
    # reparent here, including after the foreground client disappears.
    if ctypes.CDLL(None).prctl(PR_SET_CHILD_SUBREAPER, 1, 0, 0, 0):
        raise RuntimeError("Cannot supervise local descendants")
    with subprocess.Popen([sys.executable, "-ISB", *sys.argv[1:]]) as probe:
        try:
            probe.wait(timeout=5)
        except subprocess.TimeoutExpired:
            probe.kill()
    while True:
        try:
            os.wait()
        except ChildProcessError:
            break
    # Preserve the actual entry point PID in the client's process history.
    print(f"\n{probe.pid}", file=sys.stderr)
    return probe.returncode


if __name__ == "__main__":
    sys.exit(run())
