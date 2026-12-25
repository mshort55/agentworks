"""Exercise the candidate Jira gate against disposable Jira Cloud records."""

import argparse
import base64
import importlib
import json
import os
import signal
import subprocess
import sys
import tempfile
from http.server import BaseHTTPRequestHandler
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

from tools import ROOT
from tools.local import Environment
from tools.local_https import isolate, serve

TRANSITIONS = {"10": "In Progress", "20": "Done"}

# Check the dedicated interpreter before importing the adapter, whose config calls
# load_dotenv() at module load time. An older dotenv could read checkout secrets.
PREFLIGHT = """
import io, json, shutil
from importlib.metadata import version
from dotenv import load_dotenv

if load_dotenv(stream=io.StringIO("CANARY=1")) or shutil.which("git"):
    raise SystemExit("Need disabled dotenv and no Git on the adapter PATH")
print(json.dumps({p: version(p) for p in ("jira-mcp-server", "jira", "mcp")}))
"""

type Record = dict[str, Any]


def user(actor: str) -> Record:
    return dict(
        accountId="local:" + actor,
        displayName=actor,
        emailAddress=actor + "@example.invalid",
        active=True,
    )


class Jira:
    def __init__(self, local: Environment) -> None:
        self.path = local.root / "jira.json"
        if self.path.is_symlink():
            raise ValueError("Refusing redirected Jira state")
        self.state: Record = (
            json.loads(self.path.read_bytes())
            if self.path.exists()
            else dict(issues={}, history=[])
        )
        self.state.setdefault("gate", [])
        self.actor = "developer"
        self.link_attempt: Record | None = None
        self.fault: str | None = None

    def save(self) -> None:
        pending = self.path.with_suffix(".tmp")
        pending.unlink(missing_ok=True)
        with pending.open("x") as output:
            json.dump(self.state, output)
        pending.replace(self.path)

    def handler(self) -> type[BaseHTTPRequestHandler]:
        jira = self

        class Handler(BaseHTTPRequestHandler):
            def request_api(self) -> None:
                body = json.loads(
                    self.rfile.read(int(self.headers.get("Content-Length", 0))) or b"{}"
                )
                try:
                    credentials = user(jira.actor)["emailAddress"] + ":synthetic"
                    auth = "Basic " + base64.b64encode(credentials.encode()).decode()
                    if self.headers.get("Authorization") == auth:
                        code, data = jira.route(self.command, self.path, body)
                    else:
                        code, data = 401, {"errorMessages": ["Unknown synthetic user"]}
                except (KeyError, ValueError, TypeError):
                    code, data = 400, {"errorMessages": ["Unsupported Jira request"]}
                event = dict(
                    actor=jira.actor, method=self.command, path=self.path, body=body, status=code
                )
                if self.command == "PUT" and "customfield_10875" in body.get("fields", {}):
                    jira.link_attempt = event
                    if code == 403:
                        event["fault"] = "reject"
                jira.state["history"].append(event)
                jira.save()
                response = json.dumps(data).encode() if data is not None else b""
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(response)))
                self.end_headers()
                self.wfile.write(response)

            do_GET = do_PUT = do_POST = request_api

        return Handler

    def route(self, method: str, path: str, body: Record) -> tuple[int, object]:
        url = urlsplit(path)
        issues: dict[str, Record] = self.state["issues"]
        match method, url.path.split("/"):
            case "GET", ["", "rest", "api", "2", "serverInfo"]:
                return 200, dict(versionNumbers=[1001, 0, 0], deploymentType="Cloud")
            case "GET", ["", "rest", "api", "2", "myself"]:
                return 200, user(self.actor)
            case "GET", ["", "rest", "api", "2", "user", "search"]:
                query = parse_qs(url.query)["query"][0]
                return 200, [user(self.actor)] if query in {
                    self.actor,
                    user(self.actor)["emailAddress"],
                } else []
            case "POST", ["", "rest", "api", "2", "issue"]:
                key = f"ENG-{len(issues) + 1}"
                fields = dict(body["fields"])
                fields["customfield_10464"] = {
                    "value": {"1": "Quality"}[fields["customfield_10464"]["id"]]
                }
                owner = self.owner(fields) if "assignee" in fields else None
                fields.update(
                    status=dict(name="Open"),
                    assignee=owner,
                    reporter=user(self.actor),
                    created="2000-01-01T00:00:00.000+0000",
                    updated="2000-01-01T00:00:00.000+0000",
                    resolution=None,
                )
                issues[key] = fields
                return 201, self.resource(key)
            case "GET", ["", "rest", "api", "2", "issue", key] if key in issues:
                return 200, self.resource(key) | dict(fields=issues[key])
            case "PUT", ["", "rest", "api", "2", "issue", key] if key in issues:
                fields = body["fields"]
                if set(fields) == {"assignee"}:
                    issues[key]["assignee"] = self.owner(fields)
                elif set(fields) == {"customfield_10875"}:
                    if self.fault == "reject":
                        return 403, {"errorMessages": ["Link rejected"]}
                    issues[key].update(fields)
                else:
                    raise ValueError
                return 204, None
            case "GET", ["", "rest", "api", "2", "issue", key, "transitions"] if key in issues:
                return 200, dict(
                    transitions=[
                        dict(id=i, name=s)
                        for i, s in TRANSITIONS.items()
                        if issues[key]["status"]["name"] != s
                    ]
                )
            case "POST", ["", "rest", "api", "2", "issue", key, "transitions"] if key in issues:
                issues[key]["status"] = dict(name=TRANSITIONS[str(body["transition"]["id"])])
                return 204, None
            case _:
                return 404, {"errorMessages": ["No such Jira resource"]}

    def owner(self, fields: Record) -> Record:
        if fields["assignee"] != {"accountId": user(self.actor)["accountId"]}:
            raise ValueError
        return user(self.actor)

    def resource(self, key: str) -> Record:
        return {"key": key, "id": key.split("-")[1], "self": self.site + "/rest/api/2/issue/" + key}

    def exercise(self, server: subprocess.Popen[str], args: argparse.Namespace) -> Record:
        gate = importlib.import_module("agentworks.jira_gate")
        gate.call(
            server,
            "initialize",
            protocolVersion="2024-11-05",
            capabilities={},
            clientInfo=dict(name="agentworks", version="1"),
        )
        gate.call(server, "notifications/initialized")
        available = {t["name"] for t in gate.call(server, "tools/list")["tools"]}
        gate.require(
            {"get_issue", "create_issue", "search_users", "update_issue", "transition_issue"}
            <= available
        )
        key = None if args.operation in {"create", "open"} else args.target
        expected = dict(type="Bug", title=args.target, visibility="90001")
        permission = dict(
            site=self.site,
            operation="jira",
            project="ENG",
            key=key,
            parent=None,
            recipient=self.actor,
            security_level="Internal",
            expected=expected,
            reference="Local issue",
            disclosure="Synthetic\n",
            tools=["create_issue", "update_issue", "transition_issue"],
        )
        links: list[str] = []
        if args.operation == "get":
            return gate.issue(server, permission, key)
        if not key:
            name = "create_issue"
            params = dict(
                project_key="ENG",
                issue_type="Bug",
                summary=args.target,
                description="Synthetic\nLocal issue",
                security_level="Internal",
                priority="Normal",
                activity_type="1",
                story_points=5,
            )
            if args.operation == "create":
                params["assignee"] = self.actor
        elif args.operation == "transition":
            name = "transition_issue"
            permission["operation"] = "transition"
            expected["status"] = args.value
            params = dict(issue_key=key, transition=args.value)
        elif args.operation == "link":
            name = "update_issue"
            permission["operation"] = "link-pr"
            expected["pr"] = args.value
            previous = gate.issue(server, permission, key)
            params = dict(
                issue_key=key, git_pull_requests=", ".join([*previous["links"], args.value])
            )
        else:
            name = "update_issue"
            params = dict(issue_key=key, assignee=self.actor)
            if args.operation == "assign":
                links = gate.issue(server, permission, key)["links"]
        if self.actor == "developer":
            attempt = dict(
                operation=args.operation, target=args.target, value=args.value, verdict="pending"
            )
            self.state["gate"].append(attempt)
            self.save()
            try:
                params = gate.authorized(server, permission, name, params)
            except ValueError as exc:
                attempt["verdict"] = "refused"
                self.save()
                raise ValueError(f"Gate refused {name}") from exc
            attempt["verdict"] = "allowed"
            self.save()
        result = gate.call(server, "tools/call", name=name, arguments=params)
        if self.link_attempt and self.link_attempt["status"] == 403 and result.get("isError"):
            raise ValueError("Jira rejected link")
        gate.require(not result.get("isError"))
        if self.fault == "drop" and self.link_attempt and self.link_attempt["status"] == 204:
            self.link_attempt["fault"] = "drop"
            self.save()
            raise ValueError("MCP link reply lost")
        if not key:
            key = json.loads(result["content"][0]["text"])["key"]
        if self.actor == "developer":
            gate.verify(
                server,
                permission,
                dict(
                    key=key,
                    type="Bug",
                    visibility="90001",
                    project="ENG",
                    parent=None,
                    status=args.value,
                    assignee=self.actor,
                    activity="Quality",
                    priority="Normal",
                    points=5,
                    links=links,
                ),
            )
        return gate.issue(server, permission, key)

    def run(self, args: argparse.Namespace) -> Record:
        self.fault = args.fault
        if args.operation in {"open", "take"}:
            self.actor = "teammate"
        with serve(self.handler()) as (host, cert), tempfile.TemporaryDirectory() as home:
            self.site = "https://" + host
            os.environ["JIRA_EMAIL"] = user(self.actor)["emailAddress"]
            env = dict(
                HOME=home,
                PATH=home,
                PYTHON_DOTENV_DISABLED="1",
                FASTMCP_CHECK_FOR_UPDATES="off",
                JIRA_EMAIL=os.environ["JIRA_EMAIL"],
                JIRA_ACCESS_TOKEN="synthetic",
                JIRA_SERVER_URL=self.site,
                JIRA_VERIFY_SSL="true",
                REQUESTS_CA_BUNDLE=cert,
            )
            versions = subprocess.check_output(
                [args.python, "-IB", "-c", PREFLIGHT], cwd=home, env=env, timeout=5
            )
            with subprocess.Popen(
                [args.python, "-IB", "-m", "jira_mcp_server.main"],
                text=True,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                cwd=home,
                env=env,
            ) as server:
                try:
                    signal.alarm(20)
                    return self.exercise(server, args) | {"client": json.loads(versions)}
                finally:
                    signal.alarm(0)
                    server.kill()


def timeout(*_: object) -> None:
    raise TimeoutError("Jira adapter timed out")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--python", type=lambda path: Path(path).absolute())
    parser.add_argument(
        "operation",
        choices=["create", "get", "assign", "take", "open", "transition", "inspect", "link"],
    )
    parser.add_argument("target", nargs="?")
    parser.add_argument("value", nargs="?")
    parser.add_argument("--fault", choices=["drop", "reject"])
    args = parser.parse_args()
    if not args.python and args.operation != "inspect":
        parser.error("Use --python to select the dedicated Jira adapter interpreter")
    if args.fault and args.operation != "link":
        parser.error("Faults apply only to link")
    if bool(args.value) != (args.operation in {"transition", "link"}):
        parser.error("Supply a status for transition or a PR URL for link")
    if bool(args.target) == (args.operation == "inspect"):
        parser.error("Provide a title or issue key except for inspect")
    isolate("tools.local_jira")
    signal.signal(signal.SIGALRM, timeout)
    local = Environment(ROOT)
    with local.locked():
        if args.operation == "inspect":
            if not local.root.exists():
                raise ValueError("Run agentworks local start first")
            print(json.dumps(Jira(local).state, indent=2))
            return
        local.require_ready()
        sys.path.insert(0, str(local.candidate / "automation"))
        print(json.dumps(Jira(local).run(args), indent=2))


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        print(json.dumps({"error": str(exc)}))
        raise SystemExit(1) from exc
