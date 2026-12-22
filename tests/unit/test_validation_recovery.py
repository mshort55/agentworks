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


def test_replacement_retains_interrupted_owner_and_prior_evidence() -> None:
    evidence = dict(result="prior validation")
    previous = dict(RUNNING, history=[evidence])
    replacement = recovery.interrupted(previous, ATTEMPT)
    assert replacement
    replacement.update(execution="new-worker", attempt="new-job")
    prior, stopped = replacement["history"]
    assert prior == evidence
    assert (stopped["attempt"], stopped["execution"]) == ("job", "worker")
    assert previous["history"] == [evidence]


def test_interrupted_read_only_report_does_not_offer_delivery_retry() -> None:
    failed = recovery.interrupted(dict(RUNNING, delivery_enabled=False, recovery=True), ATTEMPT)
    assert failed and failed["status"] == "failed"
    assert "Inspect the private report" in failed["error"]
    assert "Retry" not in failed["error"]
