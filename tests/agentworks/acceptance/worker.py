"""One ordered assignment inside a disposable checkout and network namespace."""

import os
import sys
import traceback
from importlib import import_module
from pathlib import Path
from typing import cast

from .loopback import enable_loopback
from .metrics import Timer
from .records import ROOT, Assignment, Check, Driver, Observation, Shared, now, read, write
from .selection import exact, simulation
from .session import Run
from .simulations import driver as simulations
from .simulations.fixtures import batch


def observe(path: Path, assignment: Assignment, check: Check, shared: Shared) -> Observation:
    started = now()
    timer = Timer()
    baseline = None
    if "fixtures" in shared:
        from test_factory import installations

        baseline = installations, installations.builds, installations.hits

    def save(observation: Observation, **fields: str) -> None:
        timing = timer.elapsed()
        if baseline:
            cache, builds, hits = baseline
            timing.update(installations=cache.builds - builds, copies_from_cache=cache.hits - hits)
        write(
            path,
            dict(
                version=1,
                run=assignment["run"],
                attempt=assignment["attempt"],
                check=check,
                started=started,
                timing=timing,
                observation=observation,
                **fields,
            ),
        )

    try:
        driver = cast(Driver, import_module(f"acceptance.{check['area']}.driver"))
        if check["area"] == "local":
            shared["checkpoint"] = lambda partial: save(dict(partial, interrupted=True))
        observation = driver.run(check, shared)
    except Exception as exc:
        # stderr and exception messages can contain raw tool output.
        source = traceback.extract_tb(exc.__traceback__)[-1]
        observation = dict(
            error=type(exc).__name__, source=f"{Path(source.filename).name}:{source.lineno}"
        )
    save(observation, finished=now())
    return observation


def execute(path: Path) -> None:
    enable_loopback()
    os.chdir(ROOT)
    assignment = cast(Assignment, read(path))
    root = path.parents[2]
    run = cast(Run, read(root / "run.json"))
    checks = assignment["checks"]
    attempt = assignment["attempt"]
    if (
        assignment["run"] != root.name
        or run["run"] != root.name
        or checks != run["checks"]
        or checks != exact(run["selection"])
        or assignment["assignment"] != checks[0]["group"]
        or path != root / checks[0]["group"] / str(attempt) / "work.json"
    ):
        raise ValueError("Assignment must match the exact ordered selection and current catalog.")
    if checks[0]["mode"] == "live" or checks[0]["scope"] == "control":
        raise ValueError("No live or blind dispatch through the worker.")
    shared: Shared = {}
    if len(checks) > 1:
        if run["inputs"] != "synthetic" or attempt != 1:
            raise ValueError("Only new synthetic batches can share a worker.")
        for check in checks:
            simulation(check)
        shared = batch(checks)
    try:
        for check in checks:
            artifact = root / check["group"] / str(attempt) / (check["id"] + ".json")
            data = observe(artifact, assignment, check, shared)
            if len(checks) > 1 and (
                "error" in data or simulations.review(check, data)[0] not in ("passed", "partial")
            ):
                break
    finally:
        if "cleanup" in shared:
            shared["cleanup"]()


if __name__ == "__main__":
    execute(Path(sys.argv[1]))
