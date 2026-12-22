"""Shared decisions after platform-specific shutdown and authorization checks."""

import pytest
from agentworks import recovery

ATTEMPT = dict(run="run", revision="rev", attempt="job", execution="worker")
RUNNING = dict(ATTEMPT, stage="validate", status="running")


def test_validation_can_be_replaced_once() -> None:
    replacement = recovery.interrupted(RUNNING, ATTEMPT)
    assert replacement and replacement["recovery"] and replacement["origin_attempt"] == "job"
    assert replacement["status"] == "running"
    second = dict(ATTEMPT, execution="second", attempt="next")
    failed = recovery.interrupted(dict(replacement, **second), second)
    assert failed and failed["status"] == "failed" and "Retry" in failed["error"]


@pytest.mark.parametrize("field", ATTEMPT)
def test_stale_interruption_cannot_replace_validation(field: str) -> None:
    assert recovery.interrupted(RUNNING, ATTEMPT | {field: "other"}) is None


def test_retry_is_bound_to_the_failed_execution_and_revision() -> None:
    failed = dict(RUNNING, status="failed")
    request = dict(operation="retry", run="run", revision="rev", execution="worker")
    assert recovery.retryable(failed, request)
    assert not recovery.retryable(RUNNING, request)
    for field in request:
        assert not recovery.retryable(failed, dict(request, **{field: "other"}))
