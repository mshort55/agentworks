"""Exercise Jira worker reports before dispatching any implementation."""

import json
from itertools import product

import pytest
from agentworks import results
from agentworks.contracts import JsonObject

CURRENT = dict(run="run", revision="a" * 40, stage="jira", execution="worker")


def assignment(*, reuse: bool = False) -> JsonObject:
    record: JsonObject = dict(
        CURRENT,
        item=dict(target="team/app", type="Bug"),
        destinations={"team/app": dict(visibility="90001")},
        jira="developer",
        history=[],
        status="running",
    )
    if reuse:
        record["item"]["key"] = "ENG-42"
    else:
        record["reference"] = "agentworks-42"
    return record


def completed(*, reuse: bool = False) -> JsonObject:
    evidence: JsonObject = dict(
        key="ENG-42",
        type="Bug",
        project="ENG",
        assignee="teammate",
        activity="Quality",
        activity_reason="Routine defect",
        priority="Normal",
        visibility="90001",
        links=[],
        parent=None,
        fields_verified=True,
        points=5,
    )
    if not reuse:
        evidence.update(
            reference="agentworks-42",
            grade="A",
            grades=["A"],
            duplicates_checked=True,
            disclosure_verified=True,
            reassignment_verified=True,
            reassignment="Jira history shows the teammate taking over after creation.",
        )
    return dict(CURRENT, outcome="complete", evidence=evidence)


@pytest.mark.parametrize("reuse", [False, True], ids=["created", "reused"])
def test_verified_transfer_queues_implementation_once(reuse: bool) -> None:
    record = assignment(reuse=reuse)
    raw = json.dumps(completed(reuse=reuse))
    results.accept(record, raw)
    assert (record["stage"], record["status"]) == ("implement", "queued")
    assert record["issue"]["assignee"] == "teammate"
    with pytest.raises(ValueError):
        results.accept(record, raw)
    assert len(record["history"]) == 1


@pytest.mark.parametrize("missing", ["reassignment", "reassignment_verified"])
def test_only_current_verified_recovery_can_advance_once(missing: str) -> None:
    """Try every three-result history, including late reports after acceptance."""
    reply = completed()
    unexplained = reply["evidence"].copy()
    del unexplained[missing]
    messages = {
        "old": json.dumps(dict(reply, execution="previous")),
        "different": json.dumps(dict(reply, evidence=dict(reply["evidence"], key="ENG-43"))),
        "unexplained": json.dumps(dict(reply, evidence=unexplained)),
        "current": json.dumps(reply),
    }
    for history in product(messages, repeat=3):
        record = dict(assignment(), saved_key="ENG-42", recovery=True)
        accepted = False
        for name in history:
            if not accepted and name == "current":
                results.accept(record, messages[name])
                accepted = True
                assert record["issue"]["key"] == "ENG-42", history
                assert (record["stage"], record["status"]) == ("implement", "queued"), history
            else:
                before = json.dumps(record)
                with pytest.raises(ValueError):
                    results.accept(record, messages[name])
                assert json.dumps(record) == before, history
            assert len(record["history"]) == int(accepted), history


def test_unexplained_new_owner_cannot_queue_implementation() -> None:
    record = assignment()
    reply = completed()
    del reply["evidence"]["reassignment"]
    del reply["evidence"]["reassignment_verified"]
    with pytest.raises(ValueError):
        results.accept(record, json.dumps(reply))
    assert record == assignment()
