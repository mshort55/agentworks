"""A required Invoke case must pass its assertions to count as a pass."""

import json
import unittest

import pytest

from tests.agentworks.acceptance.metrics import run_cases


def test_expected_failure_stops_the_batch(capsys: pytest.CaptureFixture[str]) -> None:
    started: list[str] = []

    class Required(unittest.TestCase):
        @unittest.expectedFailure
        def defect(self) -> None:
            started.append("defect")
            self.fail("Known defect")

        def later(self) -> None:
            started.append("later")

    case = Required("defect")
    assert not run_cases([case, Required("later")])
    assert started == ["defect"]
    record = json.loads(capsys.readouterr().out)
    assert record["case"] == case.id()
    assert record["state"] == "failed"
