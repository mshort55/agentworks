"""The local scheduler owns one directory lease until it exits."""

import fcntl
import os
import sqlite3
import subprocess
import sys
import time
from pathlib import Path

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from tools.local import Environment


def _lease(env: Environment) -> int:
    fd = os.open(env.root, os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        os.close(fd)
        raise
    return fd


def start(env: Environment) -> None:
    if env.paused.exists():
        return
    try:
        fd = _lease(env)
    except BlockingIOError:
        return
    try:
        subprocess.Popen(
            [
                sys.executable,
                "-ISB",
                env.candidate / "tools/local_daemon.py",
                str(fd),
                env.worktree,
            ],
            pass_fds=(fd,),
            start_new_session=True,
            env=env.env,
            cwd=env.root,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
    finally:
        os.close(fd)


def stop(env: Environment) -> None:
    """Called under the exclusive lifecycle lease. Workers hold shared leases."""
    if not env.root.exists():
        return
    signal = env.root / "stop-scheduler"
    deadline = time.monotonic() + 2
    while True:
        try:
            fd = _lease(env)
        except BlockingIOError:
            if time.monotonic() > deadline:
                raise
            signal.mkdir(exist_ok=True)
            time.sleep(0.02)
        else:
            os.close(fd)
            if signal.exists():
                signal.rmdir()
            return


def serve(env: Environment, fd: int) -> None:
    while (
        env.root.exists()
        and os.path.samestat(os.fstat(fd), env.root.stat())
        and not (env.root / "stop-scheduler").exists()
    ):
        try:
            if not env.paused.exists() and env.database.exists():
                with env.locked(shared=True):
                    if env.database.is_symlink():
                        return
                    if not env.paused.exists():
                        if "tools.local_progress" not in sys.modules:
                            env.require_ready()
                            sys.path.insert(0, str(env.candidate / "automation"))
                        from tools.local_progress import progress

                        progress(env, automatic=True)
        except BlockingIOError:
            pass
        except (OSError, ValueError, sqlite3.Error, subprocess.SubprocessError):
            # The next pass rechecks persisted work. Explicit progress surfaces errors.
            time.sleep(0.5)
        time.sleep(0.2)


if __name__ == "__main__":
    serve(Environment(Path(sys.argv[2])), int(sys.argv[1]))
