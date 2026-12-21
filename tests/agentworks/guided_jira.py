# Adapted for agentworks from the Apache-2.0 verification tools. See NOTICE.
"""Single-issue Jira service double for the controlled Codex turn."""

import json
from pathlib import Path
import sys

import pagination as bug


store = Path("jira.json")
state = json.loads(store.read_text()) if store.exists() else dict(calls=[], comments=[], links=[])
operation = sys.argv[1]
data = json.loads(sys.argv[2]) if len(sys.argv) > 2 else None
if operation == "create":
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
