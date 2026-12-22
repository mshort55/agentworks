"""Deterministic reduced worker. No service, provider or model access."""

import json
import os
import sys
import time
from pathlib import Path


def main() -> None:
    task = json.load(sys.stdin)
    sys.path[:0] = [str(Path(__file__).resolve().parents[1]), task["automation"]]
    from tools.local_run import Store

    store = Store(Path(task["database"]))
    result = task["identity"]
    store.observe(
        result["run"], dict(kind="start", pid=os.getpid(), ticket=task["ticket"], **result)
    )
    deadline = time.monotonic() + 10
    while (store.database.parent / "hold-worker").exists():
        if time.monotonic() >= deadline:
            raise SystemExit("Synthetic worker timed out")
        time.sleep(0.02)
    if result["stage"] == "validate":
        result.update(outcome="complete", evidence=task["plan"])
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
