"""Log every attempted Jira operation before any provider-side guard."""

import json
import signal
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parents[1] / "agentworks"))
import jira_service

signal.alarm(5)
for line in sys.stdin:
    request = json.loads(line)
    assert request["method"] == "tools/call"
    params = request["params"]
    name, args = params["name"], params["arguments"]
    with Path("calls").open("a") as log:
        print(name, file=log)
    if name == "create_issue":
        Path("create").write_text(json.dumps(args))
        saved = dict(
            key="ENG-42",
            project=args["project_key"],
            type=args["issue_type"],
            description=args["description"],
            assignee="developer" if args["assignee"] == "tenant:developer" else args["assignee"],
            links=[],
            parent=None,
            points=args["story_points"],
            activity=args["activity_type"],
            visibility="90001",
            priority=args["priority"],
        )
        Path("jira.json").write_text(json.dumps(saved))
        value = dict(key="ENG-42")
    elif name == "update_issue":
        # Deliberately accept a stale assignment so a broken gate changes the issue.
        assert args == dict(issue_key="ENG-42", assignee="tenant:developer")
        path = Path("jira.json")
        path.write_text(json.dumps(dict(json.loads(path.read_text()), assignee="developer")))
        value = {}
    else:
        value = jira_service.invoke(name, args)
    result = dict(content=[dict(type="text", text=json.dumps(value))])
    if name == "create_issue" and Path("mode").read_text() == "lost-create":
        result = dict(isError=True, content=[])
    print(json.dumps(dict(jsonrpc="2.0", id=request["id"], result=result)), flush=True)
