r"""Time named synthetic regressions and simulations in a disposable worker.

From a clean checkout, run e.g.
python3 -m tests.agentworks.acceptance.timing \
    --case test_factory.Factory.test_plan_required_before_any_request \
    --check jira.duplicate-pause --check jira.duplicate-brief

Repeat --case or --check for each explicit selection. Regression methods always
run before checks. Each process starts cold. This produces timings only. Use
verify-agentworks for independent, durable single-check evidence.
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
import tempfile
import unittest
from collections import Counter
from importlib import import_module
from pathlib import Path
from time import monotonic

from . import isolation, session
from .loopback import enable_loopback
from .records import Check, Shared, catalog
from .simulations import driver

MODULES = {
    "test_factory",
    "test_delivery",
    "test_roles",
    "test_checks",
    "test_controls",
    "test_parallel",
    "test_upgrade",
    "test_transfer",
}


def method(name: str) -> unittest.TestCase:
    module, cls, test = name.rsplit(".", 2)
    if module not in MODULES or not test.startswith("test_"):
        raise ValueError("Expected an exact synthetic delivery method")
    from test_factory import FactoryFixture

    fixture = getattr(import_module(module), cls, None)
    if not isinstance(fixture, type) or not issubclass(fixture, FactoryFixture):
        raise ValueError("Only disposable delivery fixtures can share a timing session")
    if test not in vars(fixture) or not callable(vars(fixture)[test]):
        raise ValueError("Unknown delivery method")
    case = fixture(test)
    if case.id() != name:
        raise ValueError("Unexpected test identity")
    return case


def simulation(check: Check) -> Check:
    fixtures = check.get("fixtures", [])
    if (
        check["area"] != "simulations"
        or check["mode"] != "simulation"
        or check["scope"] not in ("original", "interaction")
        or check.get("requires") != ["git"]
        or not fixtures
    ):
        raise ValueError("Expected a controlled, Git-only delivery simulation")
    for name in fixtures:
        method(name)
    return check


def emit(start: float, **fields: object) -> None:
    print(json.dumps(dict(seconds=round(monotonic() - start, 4), **fields)), flush=True)


def measure() -> None:
    enable_loopback()
    from test_factory import ready_installation

    parser = argparse.ArgumentParser(allow_abbrev=False)
    parser.add_argument("--case", action="append", default=[])
    parser.add_argument("--check", action="append", default=[])
    args = parser.parse_args()
    checks = catalog()
    try:
        cases = [method(name) for name in args.case]
        selected = [simulation(checks[key]) for key in args.check]
    except (ValueError, KeyError) as exc:
        parser.error(str(exc))
    if (not cases and not selected) or len(set(args.check)) != len(selected):
        parser.error("Name exact delivery cases or distinct simulation IDs.")
    shared: Shared = {"fixtures": {}}
    start = monotonic()
    for case in cases:
        before = monotonic()
        result = unittest.TextTestRunner(verbosity=2).run(case)
        ok = result.wasSuccessful() and result.testsRun == 1 and not result.skipped
        emit(before, case=case.id(), state="passed" if ok else "failed")
        if not ok:
            raise SystemExit(1)
    pending = Counter(name for row in selected for name in row.get("fixtures", []))
    reused = 0
    for check in selected:
        before = monotonic()
        data = driver.run(check, shared)
        # Discard large snapshots after the last selected consumer.
        pending.subtract(check.get("fixtures", []))
        shared["fixtures"] = {
            key: value for key, value in shared["fixtures"].items() if pending[key[0]]
        }
        state, reason, _ = driver.review(check, data)
        variants = data["variants"]
        hits = sum(v["reused"] for v in variants)
        reused += hits
        emit(
            before,
            check=check["id"],
            state=state,
            executed=len(variants) - hits,
            reused=hits,
            fixtures=[{k: v[k] for k in ("fixture", "seconds", "reused")} for v in variants],
        )
        if state not in ("passed", "partial"):
            raise SystemExit(reason)
    info = ready_installation.cache_info()
    emit(
        start,
        cases=len(cases),
        checks=len(selected),
        installations=info.misses,
        copies_from_cache=info.hits,
        reused=reused,
    )


def main() -> None:
    if not sys.argv[1:] or "--help" in sys.argv[1:]:
        print(__doc__)
        return
    candidate = session.candidate()
    if not candidate:
        raise SystemExit("Commit the benchmark candidate in a clean checkout first.")
    start = monotonic()
    with tempfile.TemporaryDirectory() as tmp:
        folder = Path(tmp)
        env = isolation.prepare(folder, candidate, None)
        if env is None:
            raise SystemExit("Could not stage the candidate")
        command = "from acceptance.timing import measure; measure()"
        code = subprocess.run(
            ["unshare", "-nr", sys.executable, "-B", "-c", command, *sys.argv[1:]],
            cwd=folder / "repo/tests/agentworks",
            env=env,
        ).returncode
    emit(start, candidate=candidate, exit_code=code)
    raise SystemExit(code)


if __name__ == "__main__":
    main()
