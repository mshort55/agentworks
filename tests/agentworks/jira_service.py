"""Controlled Jira MCP stdio transport for the isolated delivery worker."""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from agentworks.contracts import JsonObject
import json
import os
import sys
from pathlib import Path


def invoke(tool: str, args: JsonObject) -> JsonObject | list[JsonObject]:
    home = Path.home()
    mode = (home / "mode").read_text()
    assert os.environ["JIRA_SERVER_URL"] == "https://jira.invalid"
    assert os.environ["JIRA_API_TOKEN"].startswith("openshell:resolve:")
    if tool == "search_users":
        assert args == {"query": "dev@example.test"}
        user = dict(
            account_id="tenant:developer",
            name=None,
            display_name="developer",
            email_address="dev@example.test",
            active=mode != "inactive-user",
        )
        if mode == "unclear":
            return []
        if mode == "many-recipients":
            return [user, dict(user, account_id="tenant:developer-two")]
        return [user]
    if tool == "search_issues":
        import re

        match = re.fullmatch(
            r'issue in linkedIssues\("([A-Z]+-\d+)", "is blocked by"\)', args["jql"]
        )
        assert match
        saved = json.loads((home / (match[1] + ".json")).read_bytes())
        return [dict(key=key) for key in saved.get("blocks", {})]
    if tool in ("get_issue", "transition_issue", "update_issue", "add_comment", "edit_comment"):
        key = args["issue_key"]
        path = home / (key + ".json" if (home / "tickets.json").exists() else "jira.json")
        if tool != "get_issue":
            if "jira-write" not in json.loads(Path("providers").read_bytes()):
                raise PermissionError("Denied by read-only credential")
            issue = json.loads(path.read_bytes())
            if tool == "transition_issue":
                issue["status"] = args["transition"]
            elif tool in ("add_comment", "edit_comment"):
                comments = issue.setdefault("comments", [])
                identifier = args.get("comment_id", str(7 + len(comments)))
                if tool == "edit_comment":
                    comments[int(identifier) - 7] = args["comment"]
                else:
                    comments.append(args["comment"])
                operation = "edit-findings" if tool == "edit_comment" else "findings"
                with (home / "events.jsonl").open("a") as out:
                    print(json.dumps(dict(operation=operation, id=identifier, key=key)), file=out)
                path.write_text(json.dumps(issue))
                return dict(id=identifier, body=args["comment"], author="developer")
            elif "description" in args:
                issue["description"] = args["description"]
            elif "activity_type" in args:
                assert set(args) == {"issue_key", "activity_type"}
                issue["activity"] = args["activity_type"]
                with (home / "events.jsonl").open("a") as out:
                    print(
                        json.dumps(dict(operation="repair", key=key, activity=issue["activity"])),
                        file=out,
                    )
            else:
                assert (
                    args == dict(issue_key=key, assignee="tenant:developer")
                    and not issue["assignee"]
                )
                issue["assignee"] = "developer"
            path.write_text(json.dumps(issue))
        if Path("assignment.json").is_file():
            task = json.loads(Path("assignment.json").read_bytes())
            if Path(task["execution"] + ".json").is_file():
                with (home / "events.jsonl").open("a") as out:
                    print(
                        json.dumps(
                            dict(
                                operation="mcp-readback",
                                stage=task["stage"],
                                key=key,
                                sandbox=Path.cwd().name,
                            )
                        ),
                        file=out,
                    )
        saved = json.loads(path.read_bytes())
        description = saved.get("description", saved.get("reference", ""))
        if pg := saved.get("playground"):
            description += "\nRun: " + pg["run"] + "\nScenario: " + pg["scenario"]
        comments = list(saved.get("comments", []))
        if saved.get("question"):
            comments.append(saved["question"])
        return dict(
            key=saved["key"],
            summary=saved.get("title", "Issue"),
            description=description,
            security_level="Internal" if saved["visibility"] == "90001" else "Unknown",
            status=saved.get("status", "New"),
            project=saved["project"],
            issue_type=saved["type"],
            assignee=saved["assignee"],
            parent=dict(key=saved["parent"]) if saved["parent"] else None,
            priority=saved["priority"],
            story_points=saved.get("points"),
            activity_type=saved.get("activity"),
            git_pull_requests=", ".join(saved["links"]),
            labels=[saved.get("label")] if "label" in saved else [],
            comments=[
                dict(id=str(i), author="developer", body=body) for i, body in enumerate(comments, 7)
            ],
            url="https://jira.invalid/browse/" + saved["key"],
        )
    raise AssertionError(tool)


if __name__ == "__main__":
    for line in sys.stdin:
        message = json.loads(line)
        if "id" not in message:
            continue
        result = {}
        if message["method"] == "tools/call":
            params = message["params"]
            value = invoke(params["name"], params["arguments"])
            rows = value if isinstance(value, list) else [value]
            result = dict(content=[dict(type="text", text=json.dumps(item)) for item in rows])
        print(json.dumps(dict(jsonrpc="2.0", id=message["id"], result=result)), flush=True)
