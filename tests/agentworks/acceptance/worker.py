# Adapted for agentworks from the Apache-2.0 verification tools. See NOTICE.
"""One ordered assignment inside a disposable checkout and network namespace."""

import sys
from importlib import import_module
from pathlib import Path

from .loopback import enable_loopback
from .records import now, read, write


def execute(path):
    enable_loopback()
    import os

    from .records import ROOT

    os.chdir(ROOT)
    assignment = read(path)
    from .selection import exact

    checks = assignment["checks"]
    if len(checks) != 1 or checks != exact({"check": checks[0]["id"]}):
        raise ValueError("Assignment is not a single current catalog entry.")
    if checks[0]["mode"] == "live" or checks[0]["scope"] == "control":
        raise ValueError("No live or blind dispatch through the worker.")
    shared = {}
    try:
        for check in assignment["checks"]:
            started = now()
            try:
                driver = import_module(f"acceptance.{check['area']}.driver")
                if check["area"] == "local":

                    def checkpoint(partial):
                        write(
                            path.parent / (check["id"] + ".json"),
                            dict(
                                version=1,
                                run=assignment["run"],
                                attempt=assignment["attempt"],
                                check=check,
                                started=started,
                                observation=dict(partial, interrupted=True),
                            ),
                        )

                    shared["checkpoint"] = checkpoint
                observation = driver.run(check, shared)
            except Exception as exc:
                # stderr and exception messages can contain raw tool output.
                import traceback

                source = traceback.extract_tb(exc.__traceback__)[-1]
                observation = dict(
                    error=type(exc).__name__, source=f"{Path(source.filename).name}:{source.lineno}"
                )
            write(
                path.parent / (check["id"] + ".json"),
                dict(
                    version=1,
                    run=assignment["run"],
                    attempt=assignment["attempt"],
                    check=check,
                    started=started,
                    finished=now(),
                    observation=observation,
                ),
            )
            if "error" in observation:
                break
    finally:
        if "cleanup" in shared:
            shared["cleanup"]()


if __name__ == "__main__":
    execute(Path(sys.argv[1]))
