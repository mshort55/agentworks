"""One Linux subreaper for one reduced validation, independent of its coordinator."""

import ctypes
import json
import os
import subprocess
import sys
from pathlib import Path


def main() -> None:
    task = json.loads(sys.stdin.buffer.readline())
    sys.path[:0] = [str(Path(__file__).resolve().parents[1]), task["automation"]]
    from tools.local_run import Store

    # Adopt orphaned grandchildren even when they leave the worker's process group.
    pr_set_child_subreaper = 36
    if ctypes.CDLL(None).prctl(pr_set_child_subreaper, 1, 0, 0, 0):
        raise SystemExit("Cannot supervise worker descendants")
    store = Store(Path(task["database"]))
    identity = task["identity"]
    run = identity["run"]
    with subprocess.Popen(
        [sys.executable, "-ISB", Path(__file__).with_name("local_worker.py")],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        pass_fds=(task["lease"],),
    ) as worker:
        raw, _ = worker.communicate(json.dumps(task).encode())
    evidence = dict(ticket="", pid=worker.pid, observer=os.getpid(), **identity)
    store.observe(run, dict(kind="exit", code=worker.returncode, **evidence))
    while True:
        try:
            os.wait()
        except ChildProcessError:
            break

    # The coordinator retains stdin through result persistence. A closed pipe
    # alone says nothing about shutdown. Only this witness has reaped the tree.
    try:
        if worker.returncode == 0:
            sys.stdout.buffer.write(raw)
            sys.stdout.buffer.flush()
        else:
            print("", flush=True)
    except BrokenPipeError:
        pass
    sys.stdin.buffer.read()
    view = store.inspect(run)
    node = view["receipt"]
    if node.get("status") == "running" and node.get("execution") == identity["execution"]:
        # Only the supervisor commits shutdown against the dispatched receipt.
        # An observation alone can never authorize a new attempt.
        store.update(run, view["version"], node, dict(kind="shutdown", **evidence))


if __name__ == "__main__":
    main()
