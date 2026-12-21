# Adapted for agentworks from the Apache-2.0 verification tools. See NOTICE.
"""Simulate the immutable worker image in disposable sandbox executions."""

from hashlib import sha256
import json


def handle(root, cmd, config, failure=""):
    if cmd[:3] != ["python3", "-I", "-c"] or not cmd[3].startswith("# verify agentworks Worker"):
        return
    tools = dict(git="2.47.3", gh="2.100.0", python="3.12.16", node="24.21.0", jira="0.3.0")
    stamp = sha256(json.dumps(config["inputs"], sort_keys=True).encode()).hexdigest()
    if failure == "wrong-tools":
        tools["gh"] = "1.0.0"
    if failure == "wrong-recipe":
        stamp = "f" * 64
    if failure == "missing-jira":
        raise SystemExit(1)
    print(json.dumps(dict(tools=tools, codex=config["codex"], build=stamp)))
    raise SystemExit()
