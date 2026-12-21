# Adapted for agentworks from the Apache-2.0 verification tools. See NOTICE.
"""Simulated issued write. Exit after the service commits but before returning a key."""

import base64
import json
from pathlib import Path
import sys

path = Path(sys.argv[1])
db = json.loads(path.read_text())
run = json.loads(base64.b64decode(db["record"]["content"]))
claim = run["assignments"]["guided-api"]
assert claim["attempt"] == sys.argv[2] and claim["state"] == "started"
assert "jira" not in db
db["jira"] = [
    dict(
        key="LAB-7",
        run=run["run"],
        project="LAB",
        reference=claim["reference"],
        scenario="guided-api",
        title="[agentworks Playground] Blank title",
        labels=["agentworks-playground"],
    )
]
db["writes"].append("Jira MCP create_issue LAB-7")
path.write_text(json.dumps(db))
sys.exit(75)
