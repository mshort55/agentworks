r"""Time named synthetic regressions and simulations in a disposable worker.

From a clean checkout, run e.g.
python3 -m tests.agentworks.acceptance.timing \
    --case test_factory.Factory.test_plan_required_before_any_request \
    --check jira.duplicate-pause --check jira.duplicate-brief

Repeat --case or --check for each explicit selection. Regression methods always
run before checks. Each process starts cold. This produces timings only. Use
verify-agentworks for durable evidence. Invoke accepts the same delivery names
with uv run --locked invoke test --case NAME [--case NAME ...].
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from time import monotonic

from . import isolation, selection, session
from .loopback import enable_loopback
from .records import Check
from .simulations import driver, fixtures

# To register a staged case, review its setup, nested commands and cleanup for
# synthetic-only execution, then add its exact worker-local ID here. The class
# must also be a disposable delivery fixture in selection.DELIVERY.
DELIVERY = frozenset(
    {
        "test_factory.Factory.test_plan_required_before_any_request",
        "test_delivery.Delivery.test_clean_review_waits_for_two_isolated_workers_on_the_published_commit",
        "test_roles.Roles.test_scripts_cannot_borrow_coding_or_reviewer_authority",
        "test_transfer.Transfer.test_publisher_receives_only_the_verified_commit_after_restart",
        "test_checks.Checks.test_auto_merge_keeps_draft_and_ends_watch",
    }
)


def arguments() -> tuple[list[str], list[str]]:
    parser = argparse.ArgumentParser(allow_abbrev=False)
    parser.add_argument("--case", action="append", default=[])
    parser.add_argument("--check", action="append", default=[])
    args = parser.parse_args()
    return args.case, args.check


def select(names: list[str], ids: list[str]) -> list[Check]:
    if not names and not ids:
        raise ValueError("Select at least one delivery method or simulation ID.")
    if not all(name in DELIVERY for name in names):
        raise ValueError("Expected a registered delivery method.")
    checks = selection.exact({"check": ids}) if ids else []
    for check in checks:
        selection.simulation(check, staged=False)
    return checks


def emit(start: float, **fields: object) -> None:
    print(json.dumps(dict(seconds=round(monotonic() - start, 4), **fields)), flush=True)


def measure() -> None:
    enable_loopback()
    names, ids = arguments()
    selected = select(names, ids)
    cases = [selection.method(name) for name in names]
    for check in selected:
        selection.simulation(check)
    from test_factory import installations

    shared = fixtures.batch(selected)
    start = monotonic()
    runner = unittest.TextTestRunner(verbosity=2, failfast=True)
    for case in cases:
        before = monotonic()
        result = runner.run(unittest.TestSuite([case]))
        ok = result.wasSuccessful() and result.testsRun == 1 and not result.skipped
        emit(before, case=case.id(), state="passed" if ok else "failed")
        if not ok:
            raise SystemExit(1)
    reused = 0
    for check in selected:
        before = monotonic()
        data = driver.run(check, shared)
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
    emit(
        start,
        cases=len(cases),
        checks=len(selected),
        installations=installations.builds,
        copies_from_cache=installations.hits,
        reused=reused,
    )


def run(names: list[str], ids: list[str]) -> bool:
    select(names, ids)
    candidate = session.candidate()
    if not candidate:
        raise ValueError("Commit the candidate in a clean checkout first.")
    start = monotonic()
    with tempfile.TemporaryDirectory() as tmp:
        folder = Path(tmp)
        env = isolation.prepare(folder, candidate, None)
        if env is None:
            raise ValueError("Could not stage the candidate")
        command = "from acceptance.timing import measure; measure()"
        options = [f"--case={name}" for name in names]
        options.extend(f"--check={key}" for key in ids)
        code = subprocess.run(
            ["unshare", "-nr", sys.executable, "-B", "-c", command, *options],
            cwd=folder / "repo/tests/agentworks",
            env=env,
        ).returncode
    emit(start, candidate=candidate, exit_code=code)
    return code == 0


def main() -> None:
    if not sys.argv[1:] or "--help" in sys.argv[1:]:
        print(__doc__)
        return
    try:
        if not run(*arguments()):
            raise SystemExit(1)
    except ValueError as error:
        raise SystemExit(str(error)) from error


if __name__ == "__main__":
    main()
