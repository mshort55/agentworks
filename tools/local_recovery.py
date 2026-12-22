"""Match reduced validation activity to the current committed dispatch."""

from agentworks.contracts import JsonObject


def shutdown(view: JsonObject) -> tuple[JsonObject | None, str]:
    node = view["receipt"]
    execution = node.get("execution")
    events = [e for e in view["observations"] if e.get("execution") == execution]
    kinds = {"start", "exit", "shutdown"}
    activity = [e for e in events if e["kind"] in kinds]
    activity.extend(
        e for e in view["progress"] if e.get("execution") == execution and e["kind"] == "shutdown"
    )
    if not activity:
        return None, "Validation claimed. Worker launch uncertain."
    if all(e["kind"] == "start" for e in activity):
        return None, "Validation worker started. Exit uncertain."
    if not any(e["kind"] == "shutdown" for e in activity):
        return None, "Worker exited. Shutdown of all descendants uncertain."
    mismatch = "Shutdown evidence does not match this validation. Activity uncertain."
    commits = [
        e["kind"]
        for e in view["progress"]
        if e.get("execution") == execution and e.get("ticket") == ""
    ]
    if (
        not execution
        or node.get("attempt") != execution
        or node.get("dispatched") != execution
        or node.get("revision") != node["run"]
        or [kind for kind in commits if kind != "pending"]
        != (
            ["claim", "dispatch", "shutdown", "failed"]
            if node.get("status") == "failed"
            else ["claim", "dispatch", "shutdown"]
        )
        or [e["kind"] for e in activity] != ["start", "exit", "shutdown"]
    ):
        return None, mismatch
    witness = activity[0]
    expected = dict(
        run=node["run"],
        revision=node["revision"],
        stage="validate",
        execution=execution,
        pid=witness.get("pid"),
        observer=witness.get("observer"),
        ticket="",
    )
    if (
        not expected["pid"]
        or not expected["observer"]
        or any(e.get(k) != v for e in activity for k, v in expected.items())
    ):
        return None, mismatch
    return dict(expected, attempt=execution), "Validation shutdown confirmed."
