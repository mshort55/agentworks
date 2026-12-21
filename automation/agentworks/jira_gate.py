"""Run inside a fresh OpenShell worker. Keep the Jira server and credential in that worker."""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from typing import TYPE_CHECKING, Literal, cast, overload

if TYPE_CHECKING:
    from .contracts import JsonObject


def require(condition: object) -> None:
    if not condition:
        raise ValueError("Invalid Jira MCP evidence or unauthorized operation")


def call(server: subprocess.Popen[str], method: str, **params: object) -> JsonObject:
    if server.stdin is None or server.stdout is None:
        raise ValueError("Missing Jira transport")
    message: JsonObject = dict(jsonrpc="2.0", method=method, params=params)
    if not method.startswith("notifications/"):
        message["id"] = 1
    print(json.dumps(message), file=server.stdin, flush=True)
    if "id" in message:
        while True:
            response = json.loads(server.stdout.readline())
            if "id" not in response and response.get("method", "").startswith("notifications/"):
                continue
            require(response["id"] == 1 and not response.get("error"))
            return response["result"]
    return {}


@overload
def tool(
    server: subprocess.Popen[str], name: Literal["get_issue"], **arguments: object
) -> JsonObject: ...
@overload
def tool(
    server: subprocess.Popen[str],
    name: Literal["search_users", "search_issues"],
    **arguments: object,
) -> list[JsonObject]: ...
def tool(
    server: subprocess.Popen[str], name: str, **arguments: object
) -> JsonObject | list[JsonObject]:
    data = call(server, "tools/call", name=name, arguments=arguments)
    require(not data.get("isError"))
    require(all(item["type"] == "text" for item in data["content"]))
    values = [json.loads(item["text"]) for item in data["content"]]
    if name in ("search_users", "search_issues"):
        return (
            cast("list[JsonObject]", values[0])
            if len(values) == 1 and isinstance(values[0], list)
            else values
        )
    (item,) = values
    return item


def recipient(server: subprocess.Popen[str], email: str) -> JsonObject:
    users = tool(server, "search_users", query=email)
    require(len(users) == 1)
    (user,) = users
    require(
        user["active"] is True
        and user["email_address"] == email
        and isinstance(user["display_name"], str)
        and user["display_name"].strip()
        and isinstance(user["account_id"], str)
        and user["account_id"].strip()
    )
    return user


def issue(server: subprocess.Popen[str], p: JsonObject, key: str) -> JsonObject:
    require(
        re.fullmatch(re.escape(p["project"]) + "-[1-9][0-9]*", key)
        and (not p["key"] or key == p["key"])
    )
    saved = tool(server, "get_issue", issue_key=key)
    expected = p["expected"]
    require(
        saved["key"] == key
        and saved["url"] == p["site"] + "/browse/" + key
        and saved["security_level"] == p["security_level"]
        and saved["project"] == p["project"]
        and saved["issue_type"] == expected["type"]
        and (saved["parent"] or dict[str, object]()).get("key") == p["parent"]
    )
    if p["operation"] == "inspect":
        require(saved["status"] not in ("Closed", "Done"))
    if p["operation"] in ("inspect", "handoff") and expected["pr"]:
        require(
            expected["pr"] in [url.strip() for url in (saved["git_pull_requests"] or "").split(",")]
        )
    if ref := p["reference"]:
        require(ref in saved["description"].splitlines())
    if pg := p.get("playground"):
        lines = saved["description"].splitlines()
        require(
            saved["summary"].startswith(p["prefix"])
            and p["label"] in saved["labels"]
            and "Run: " + pg["run"] in lines
            and "Scenario: " + pg["scenario"] in lines
        )
    saved["authored"] = [item for item in saved["comments"] if item["author"] == p["recipient"]]
    saved.update(
        type=saved["issue_type"],
        activity=saved["activity_type"],
        points=saved["story_points"],
        visibility=expected["visibility"],
        parent=p["parent"],
        links=[url.strip() for url in (saved["git_pull_requests"] or "").split(",") if url.strip()],
        comments=[item["body"] for item in saved["authored"]],
    )
    return saved


def original_comment(p: JsonObject, saved: JsonObject) -> JsonObject:
    expected = p["expected"]
    prefix = p["disclosure"] + (expected["original_findings"] or expected["findings"])
    (item,) = [
        c for c in saved["authored"] if c["body"] == prefix or c["body"].startswith(prefix + "\n")
    ]
    require(
        re.fullmatch("[1-9][0-9]*", item["id"])
        and item["body"].count(p["disclosure"].strip()) == 1
        and expected["findings_comment_id"] in (None, item["id"])
    )
    return item


def verify(server: subprocess.Popen[str], p: JsonObject, evidence: JsonObject) -> str | bool:
    saved = issue(server, p, evidence["key"])
    stage = p["operation"]
    if stage == "jira":
        for k in (
            "type",
            "visibility",
            "project",
            "parent",
            "assignee",
            "activity",
            "priority",
            "points",
            "links",
        ):
            require(evidence.get(k) == saved.get(k))
    if stage in ("start", "transition", "handoff"):
        require(evidence["status"] == saved["status"])
        require(saved["status"] == p["expected"]["status"] or evidence.get("warning"))
    if stage == "link-pr":
        require(p["expected"]["pr"] in saved["links"])
    if stage == "links":
        linked = tool(
            server, "search_issues", jql=f'issue in linkedIssues("{saved["key"]}", "is blocked by")'
        )
        require(len(linked) < 100 and set(p["expected"]["links"]) <= {row["key"] for row in linked})
    if stage == "handoff":
        require(
            evidence["body"] == p["expected"]["body"]
            and saved["comments"].count(evidence["body"]) == 1
        )
    if stage == "findings":
        findings = p["expected"]["findings"]
        if p["reference"]:
            require(saved["description"].count(findings) == 1)
        else:
            item = original_comment(p, saved)
            if p["expected"]["findings_comment_id"]:
                require(
                    item["body"].endswith("\n" + findings) and item["body"].count(findings) == 1
                )
            else:
                require(item["body"] == p["expected"]["comment"])
            return item["id"]
    if stage in ("question", "revision-question"):
        require(p["expected"]["comment"] and saved["comments"].count(p["expected"]["comment"]) == 1)
    return True


# Authorize the actual arguments forwarded over stdio, including calls the
# worker did not report. A malformed or unknown tool never reaches Jira.
def authorized(
    server: subprocess.Popen[str], p: JsonObject, name: str, args: JsonObject
) -> JsonObject:
    if name in (
        "get_projects",
        "search_users",
        "get_project_versions",
        "get_project_components",
        "get_link_types",
        "debug_issue_fields",
        "search_issues",
        "get_issue",
    ):
        return args
    require(name in p["tools"])
    expected = p["expected"]
    if name == "create_issue":
        require(not p["key"] and p["reference"] and p["operation"] == "jira")
        require(
            set(args)
            <= {
                "project_key",
                "issue_type",
                "summary",
                "description",
                "security_level",
                "assignee",
                "priority",
                "activity_type",
                "story_points",
                "parent",
                "labels",
                "components",
                "target_version",
            }
        )
        require(
            args["project_key"] == p["project"]
            and args["issue_type"] == expected["type"]
            and args["summary"] == expected["title"]
            and p["reference"] in args["description"].splitlines()
            and args["description"].startswith(p["disclosure"])
            and args["security_level"] == p["security_level"]
            and args["assignee"] == p["recipient"]
            and args["activity_type"]
            and args["priority"].strip()
            and args["priority"].lower() != "undefined"
            and args.get("parent") == p["parent"]
            and type(args["story_points"]) in (int, float)
            and 0 <= args["story_points"] < float("inf")
        )
        if pg := p.get("playground"):
            lines = args["description"].splitlines()
            require(
                args["summary"].startswith(p["prefix"])
                and args["labels"] == [p["label"]]
                and "Run: " + pg["run"] in lines
                and "Scenario: " + pg["scenario"] in lines
            )
        return assign(server, p, args)
    key = args["outward_issue"] if name == "link_issue" else args["issue_key"]
    saved = issue(server, p, key)
    if name == "transition_issue":
        require(
            args == dict(issue_key=key, transition=expected["status"])
            and expected["status"]
            and saved.get("status") not in ("Closed", "Done")
        )
    elif name == "update_issue":
        if p["operation"] == "jira":
            if "activity_type" in args:
                activity = args["activity_type"]
                require(
                    p["reference"]
                    and not saved["activity"]
                    and set(args) == {"issue_key", "activity_type"}
                    and isinstance(activity, str)
                    and activity.strip()
                    and activity == expected.get("created_activity", activity)
                )
                return args
            require(
                not saved["assignee"] and args == {"issue_key": key, "assignee": p["recipient"]}
            )
            return assign(server, p, args)
        elif p["operation"] == "findings":
            require(
                p["reference"]
                and expected["findings"] not in saved["description"]
                and args
                == dict(
                    issue_key=key, description=saved["description"] + "\n" + expected["findings"]
                )
            )
        elif p["operation"] == "link-pr":
            require(
                expected["pr"] not in saved["links"]
                and args
                == dict(
                    issue_key=key, git_pull_requests=", ".join([*saved["links"], expected["pr"]])
                )
            )
        else:
            require(False)
    elif name == "edit_comment":
        require(
            p["operation"] == "findings" and not p["reference"] and expected["findings_comment_id"]
        )
        original = original_comment(p, saved)
        require(
            expected["findings"] not in original["body"]
            and p["disclosure"].strip() not in expected["findings"]
            and args
            == dict(
                issue_key=key,
                comment_id=original["id"],
                comment=original["body"] + "\n" + expected["findings"],
            )
        )
    elif name == "add_comment":
        if p["operation"] == "findings":
            require(
                not p["reference"]
                and not expected["findings_comment_id"]
                and args["comment"].count(p["disclosure"].strip()) == 1
                and not any(c.startswith(args["comment"]) for c in saved["comments"])
            )
        require(
            args
            == dict(issue_key=key, comment=expected["comment"], security_level=p["security_level"])
            and args["comment"].startswith(p["disclosure"])
            and args["comment"] not in saved["comments"]
        )
    elif name == "link_issue":
        require(
            set(args) == {"outward_issue", "inward_issue", "link_type"}
            and args["inward_issue"] in expected["links"]
            and args["link_type"] == "Blocks"
        )
    else:
        require(False)
    return args


def assign(server: subprocess.Popen[str], p: JsonObject, args: JsonObject) -> JsonObject:
    email = os.environ["JIRA_EMAIL"]
    user = recipient(server, email)
    require(user["display_name"] == p["recipient"])
    account = user["account_id"]
    return dict(args, assignee=account if ":" in account else email)


def proxy(server: subprocess.Popen[str], scope: JsonObject) -> None:
    for line in sys.stdin:
        request = json.loads(line)
        method = request["method"]
        if "id" not in request:
            continue
        reply: JsonObject = dict(jsonrpc="2.0", id=request["id"])
        try:
            if method == "initialize":
                value = dict(
                    protocolVersion=request["params"]["protocolVersion"],
                    capabilities={"tools": {}},
                    serverInfo=dict(name="jira", version="1"),
                )
            elif method == "tools/list":
                value = call(server, method)
                value = dict(tools=[t for t in value["tools"] if t["name"] in scope["tools"]])
            elif method == "tools/call":
                params = request["params"]
                name = params["name"]
                require(name in scope["tools"])
                args = authorized(server, scope["permission"], name, params["arguments"])
                if name == "create_issue":
                    scope["tools"].remove(name)
                value = call(server, method, name=name, arguments=args)
                if name == "create_issue" and not value.get("isError"):
                    (created,) = value["content"]
                    scope["permission"]["key"] = json.loads(created["text"])["key"]
                    scope["permission"]["expected"]["created_activity"] = args["activity_type"]
            else:
                require(method == "ping")
                value = {}
            reply["result"] = value
        except (ValueError, TypeError, KeyError):
            reply["error"] = dict(code=-32602, message="Outside approved Jira operation")
        print(json.dumps(reply), flush=True)


def main() -> None:
    if sys.argv[1:] == ["serve"]:
        with open("assignment.json") as data:
            request = json.load(data)
    else:
        request = json.load(sys.stdin)
    env = dict(
        os.environ,
        JIRA_SERVER_URL=request["site"],
        JIRA_EMAIL=request["email"],
        PYTHON_DOTENV_DISABLED="1",
        JIRA_VERIFY_SSL="true",
    )
    os.environ["JIRA_EMAIL"] = request["email"]
    with subprocess.Popen(
        ["/opt/jira/bin/python", "-I", "/opt/jira/mcp.py"],
        cwd="/opt/jira",
        env=env,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        text=True,
    ) as server:
        try:
            call(
                server,
                "initialize",
                protocolVersion="2024-11-05",
                capabilities={},
                clientInfo=dict(name="agentworks", version="1"),
            )
            call(server, "notifications/initialized")
            if sys.argv[1:] == ["serve"]:
                return proxy(server, request)
            if p := request.get("permission"):
                require(p["site"] == request["site"])
                if "evidence" in request:
                    result = verify(server, p, request["evidence"])
                else:
                    if p["key"]:
                        issue(server, p, p["key"])
                    if p["operation"] == "jira":
                        require(
                            recipient(server, request["email"])["display_name"] == p["recipient"]
                        )
                    result = True
            else:
                result = recipient(server, request["email"])["display_name"]
            print(json.dumps(result))
        finally:
            if server.stdin is not None:
                server.stdin.close()


if __name__ == "__main__":
    main()
