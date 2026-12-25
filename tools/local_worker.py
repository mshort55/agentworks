"""Execute one pinned, deterministic local worker task."""

import json
import os
import sys
import time
from pathlib import Path


def wait(path: Path) -> None:
    deadline = time.monotonic() + 10
    while path.exists():
        if time.monotonic() >= deadline:
            raise SystemExit("Synthetic worker timed out")
        time.sleep(0.02)


def main() -> None:
    task = json.load(sys.stdin)
    sys.path[:0] = [str(Path(__file__).resolve().parents[1]), task["automation"]]
    from tools.local_run import Store

    store = Store(Path(task["database"]))
    result = task["identity"]
    identity = dict(ticket=task["ticket"], observer=os.getppid(), **result)
    store.observe(result["run"], dict(kind="start", pid=os.getpid(), **identity))
    wait(store.database.parent / "hold-worker")
    if task.get("openshell"):
        from tools.local_openshell import perform

        perform(task)
    elif result["stage"] == "validate":
        child = store.database.parent / "hold-child"
        if child.exists():
            pid = os.fork()
            if not pid:
                os.close(1)
                os.setsid()
                wait(child)
                os._exit(0)
            store.observe(result["run"], dict(kind="child", pid=pid, **identity))
        result.update(outcome="complete", evidence=task["plan"])
    elif "clients" in task:
        from tools.local_delivery import perform

        perform(task)
    else:
        result.update(
            outcome="wait",
            evidence=dict(
                reason="Synthetic worker cannot implement changes.",
                needed="Inspect the approved ticket and use an isolated implementation worker.",
                affected=[task["ticket"]],
            ),
        )
    print(json.dumps(result))


if __name__ == "__main__":
    main()
