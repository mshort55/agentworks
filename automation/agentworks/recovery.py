"""Validation decisions after platform-specific checks of authority and activity."""

from .contracts import JsonObject
from .results import timestamp


def interrupted(node: JsonObject, stopped: JsonObject) -> JsonObject | None:
    """Only a matching interruption can spend the single automatic replacement."""
    if (
        node.get("stage") != "validate"
        or node.get("status") != "running"
        or any(
            not node.get(key) or node[key] != stopped.get(key)
            for key in ("run", "revision", "execution", "attempt")
        )
    ):
        return None
    event = dict(
        at=timestamp(),
        error="Previous validation job stopped",
        attempt=node["attempt"],
        execution=node["execution"],
    )
    node = dict(node, history=[*node.get("history", []), event])
    if node.get("recovery"):
        action = (
            "Inspect the private report" if node.get("delivery_enabled") is False else "Use Retry"
        )
        return dict(node, status="failed", error=f"Validation recovery interrupted. {action}.")
    return dict(node, recovery=True, origin_attempt=node["attempt"])


def retryable(node: JsonObject, request: JsonObject) -> bool:
    return (
        node.get("stage") == "validate"
        and node.get("status") == "failed"
        and request.get("operation") == "retry"
        and all(
            node.get(key) and node[key] == request.get(key)
            for key in ("run", "revision", "execution")
        )
    )
