"""Elapsed and CPU seconds for the runner and children it has waited for."""

import json
import unittest
from resource import RUSAGE_CHILDREN, getrusage
from time import monotonic, process_time


def cpu_seconds() -> float:
    children = getrusage(RUSAGE_CHILDREN)
    return process_time() + children.ru_utime + children.ru_stime


class Timer:
    def __init__(self) -> None:
        self.start = monotonic()
        self.cpu = cpu_seconds()

    def elapsed(self) -> dict[str, float]:
        return {
            "seconds": round(monotonic() - self.start, 4),
            "cpu_seconds": round(cpu_seconds() - self.cpu, 4),
        }

    def emit(self, **fields: object) -> None:
        print(json.dumps({**self.elapsed(), **fields}), flush=True)


def run_cases(cases: list[unittest.TestCase]) -> bool:
    runner = unittest.TextTestRunner(verbosity=2, failfast=True)
    for case in cases:
        timer = Timer()
        result = runner.run(unittest.TestSuite([case]))
        ok = (
            result.wasSuccessful()
            and result.testsRun == 1
            and not result.skipped
            and not result.expectedFailures
        )
        timer.emit(case=case.id(), state="passed" if ok else "failed")
        if not ok:
            return False
    return True
