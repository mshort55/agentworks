"""Single-issue Jira service double for the controlled Codex turn."""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from agentworks.contracts import JsonObject

import json
import sys
from pathlib import Path

import pagination as bug

store = Path("jira.json")
state: JsonObject = (
    json.loads(store.read_text()) if store.exists() else dict(calls=[], comments=[], links=[])
)
operation = sys.argv[1]
data = json.loads(sys.argv[2]) if len(sys.argv) > 2 else None
if operation == "create":
    assert data is not None
    assert "issue" not in state and state["calls"][-1] == "search"
    state["issue"] = dict(key=bug.ISSUE, status="New", **data)
elif operation == "transition":
    assert (state["issue"]["status"], data) in (("New", "In Progress"), ("In Progress", "Review"))
    state["issue"]["status"] = data
elif operation == "comment":
    state["comments"].append(data)
elif operation == "edit":
    state["issue"]["description"] = data
elif operation == "link":
    state["links"].append(data)
elif operation not in ("get", "search"):
    raise ValueError(operation)
state["calls"].append(operation)
store.write_text(json.dumps(state))
print(json.dumps(state))
