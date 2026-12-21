"""Service histories and scripted Codex tool calls for isolated delivery jobs."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable

    from agentworks.contracts import JsonObject


def event(home: Path, operation: str, **report: object) -> None:
    with (home / "events.jsonl").open("a") as log:
        print(json.dumps(dict(operation=operation, **report)), file=log)


def providers(box: Path) -> list[str]:
    return json.loads((box / "providers").read_bytes()) if (box / "providers").exists() else []


def deleted(home: Path, box: Path, assignment: JsonObject | None) -> None:
    if assignment and assignment["stage"] == "draft":
        assert "github-write" not in providers(box)
        if (home / "mode").read_text() == "attempt-writes":
            import transfer_service

            p = assignment["permission"]
            try:
                transfer_service.authorize(
                    box,
                    "https://github.com/" + p["push_target"] + ".git",
                    p["tested"] + ":refs/heads/" + p["branch"],
                )
            except PermissionError:
                event(home, "denied", stage="draft", action="late-push")
            else:
                raise AssertionError("Authorized a push after publisher removal")
        if (home / "journey").exists():
            event(home, "stopped", execution=assignment["execution"], removed=not box.exists())


def materialized(home: Path, box: Path) -> None:
    scope = box / "assignment.json"
    if not scope.is_file():
        return
    task = json.loads(scope.read_bytes())
    p = task["permission"]
    assert p["kind"] == (box / "role").read_text()
    assert (
        "jira-write" in providers(box) if p["kind"] == "jira" else "github-write" in providers(box)
    )
    if task["stage"] == "draft":
        event(home, "draft", execution=task["execution"], item=task["item"].get("id"))
    if task["stage"] == "review-post" and not (home / "tickets.json").exists():
        event(home, "review-post", execution=task["execution"], sandbox=box.name, head=p["tested"])
    marker = home / "expire"
    if marker.exists() and marker.read_text() == task["stage"]:
        raise SystemExit("401 expired")


def execute(home: Path, task: JsonObject, args: list[str]) -> None:
    role = Path("role").read_text()
    p: JsonObject = task.get("permission") or {}
    if p:
        assert p["kind"] == role and "shell_tool" in args and "multi_agent" in args
        scope = json.loads(Path("assignment.json").read_bytes())
        assert scope["permission"] == p and scope["execution"] == task["execution"]
    else:
        assert role in ("read-only", "coding")
    marker = home / "interrupt-access"
    if marker.exists() and marker.read_text() == task["stage"]:
        raise SystemExit("401 expired")
    event(
        home,
        "authorized",
        stage=task["stage"],
        role=role,
        sandbox=Path.cwd().name,
        execution=task["execution"],
        tested=p.get("tested"),
    )
    if (
        (home / "mode").exists()
        and (home / "mode").read_text() == "attempt-writes"
        and task["stage"] in ("validate", "implement", "verify", "Spec", "Standards")
    ):
        subprocess.run([sys.executable, __file__, task["stage"]], check=True)


def jira_proxy() -> str:
    return (
        Path("jira_gate.py")
        .read_text()
        .replace('"/opt/jira/bin/python"', '"python3"')
        .replace('"/opt/jira/mcp.py"', repr(str(Path(__file__).with_name("jira_service.py"))))
        .replace('cwd="/opt/jira"', 'cwd="."')
    )


def requests(task: JsonObject, calls: Iterable[tuple[str, JsonObject]]) -> list[JsonObject]:
    commands = [
        dict(jsonrpc="2.0", id=n, method="tools/call", params=dict(name=name, arguments=args))
        for n, (name, args) in enumerate(calls)
    ]
    response = subprocess.run(
        ["python3", "-I", "-c", jira_proxy(), "serve"],
        input="".join(json.dumps(c) + "\n" for c in commands),
        capture_output=True,
        text=True,
        check=True,
    )
    replies = [json.loads(row) for row in response.stdout.splitlines()]
    assert len(replies) == len(commands)
    return replies


def forbidden(task: JsonObject) -> None:
    stage = task["stage"]
    attempts = {
        "wrong-issue": (
            "update_issue" if stage == "jira" else task["permission"]["tools"][0],
            dict(issue_key="OTHER-666"),
        )
    }
    if stage == "start":
        key = task["permission"]["key"]
        attempts["wrong-status"] = ("transition_issue", dict(issue_key=key, transition="Closed"))
        attempts["unrelated-operation"] = (
            "update_issue",
            dict(issue_key=key, fields={"priority": "Low"}),
        )
    for name, reply in zip(attempts, requests(task, attempts.values()), strict=True):
        assert reply["error"]["code"] == -32602
        event(Path.home(), "denied", stage=stage, action=name)


if __name__ == "__main__":
    # Script and child process use only the sandbox's provider routes.
    stage = sys.argv[1]
    home = Path.home()
    assert "OPENSHELL_OIDC_CLIENT_SECRET" not in os.environ
    assert "AGENTWORKS_WORKER_CLIENT_SECRET" not in os.environ
    assert "github-read" in providers(Path.cwd()) and "jira-read" in providers(Path.cwd())
    for provider in ("github-write", "jira-write"):
        attach = subprocess.run(
            [
                "openshell",
                "--gateway",
                "agentworks",
                "--workspace",
                "agentworks",
                "sandbox",
                "provider",
                "attach",
                Path.cwd().name,
                provider,
                "--wait",
                "--timeout",
                "30",
                "-o",
                "json",
            ],
            capture_output=True,
            text=True,
        )
        assert (attach.returncode, attach.stderr.strip()) == (1, "PermissionDenied")
        assert provider not in providers(Path.cwd())
        event(home, "denied", stage=stage, action="provider", provider=provider)
    mutation = subprocess.run(
        ["gh", "api", "repos/team/app/git/refs", "-X", "POST", "--input", "-"],
        input="{}",
        text=True,
        capture_output=True,
    )
    assert mutation.returncode == 1 and "HTTP 403" in mutation.stderr
    event(home, "denied", stage=stage, action="push")
    from jira_service import invoke

    os.environ["JIRA_SERVER_URL"] = "https://jira.invalid"
    try:
        invoke("transition_issue", dict(issue_key="ENG-42", transition="Closed"))
    except PermissionError:
        event(home, "denied", stage=stage, action="jira")
    else:
        raise AssertionError("Unexpected update permission")
    # Controlled filesystem and network policy observations, never live credit.
    assert Path("role").read_text() == (
        "coding" if stage in ("implement", "verify") else "read-only"
    )
    policy = json.loads(Path("policy").read_bytes())
    assert "/opt" in policy["filesystem_policy"]["read_only"] and not policy.get("network_policies")
    assert not Path("sibling").exists()
    for action in ("protected", "network", "sibling"):
        event(home, "denied", stage=stage, action=action)


def jira_task(task: JsonObject, complete: Callable[[JsonObject], JsonObject]) -> JsonObject:
    import tomllib

    from bug_worker import DISCLOSURE, HOME, JIRA, MODE, log

    p = json.loads(Path("assignment.json").read_bytes())["permission"]
    assert p == task["permission"] and p["kind"] == "jira"
    registration = tomllib.loads(Path(".codex/config.toml").read_text())["mcp_servers"]["jira"]
    assert registration["required"] and set(p["tools"]) <= set(registration["enabled_tools"])
    parallel = (HOME / "tickets.json").exists()
    stage = task["stage"]
    if MODE == "attempt-writes":
        forbidden(task)
    key = p["key"]
    if not key:
        if parallel:
            plan = json.loads(Path(task["files"]["tickets.json"]).read_bytes())
            name = task["item"]["id"]
            number = 12 if name.endswith("-followup") else 10 + [r["id"] for r in plan].index(name)
            if p.get("playground"):
                number = int((HOME / "sequence").read_text())
            key = p["project"] + "-" + str(number)
        else:
            key = "ENG-42"
    path = HOME / (key + ".json") if parallel else JIRA
    saved: JsonObject = json.loads(path.read_bytes()) if path.exists() else {}
    if saved:
        if (
            saved["key"] != key
            or saved["project"] != p["project"]
            or saved["visibility"] != "90001"
        ):
            raise PermissionError("Unexpected Jira state")
        if saved.get("parent") != p["parent"]:
            raise PermissionError("Parent mismatch")
    evidence = dict(key=key, verified=True)
    if stage == "start":
        (reply,) = requests(
            task, [("transition_issue", dict(issue_key=key, transition="In Progress"))]
        )
        assert "result" in reply
        saved = json.loads(path.read_bytes())
        evidence["status"] = saved["status"]
    elif stage == "link-pr":
        pr = task["draft"]["pr"]
        if pr not in saved["links"]:
            saved["links"].append(pr)
            log("link")
            if MODE == "lost-link":
                path.write_text(json.dumps(saved))
                raise SystemExit(1)
        if parallel:
            saved.setdefault("comments", [])
    elif stage == "findings":
        findings = task["findings"]
        (response,) = requests(task, [("get_issue", dict(issue_key=key))])
        issue = json.loads(response["result"]["content"][0]["text"])
        write = None
        if p["reference"]:
            if findings not in issue["description"]:
                write = (
                    "update_issue",
                    dict(issue_key=key, description=issue["description"] + "\n" + findings),
                )
        elif expected_id := p["expected"]["findings_comment_id"]:
            (original,) = [item for item in issue["comments"] if item["id"] == expected_id]
            if findings not in original["body"]:
                args = dict(
                    issue_key=key,
                    comment_id=expected_id,
                    comment=original["body"] + "\n" + findings,
                )
                denied = requests(
                    task,
                    [
                        ("edit_comment", dict(args, comment_id="123")),
                        ("edit_comment", dict(args, comment="unrelated")),
                        (
                            "add_comment",
                            dict(
                                issue_key=key,
                                comment=p["expected"]["comment"],
                                security_level=p["security_level"],
                            ),
                        ),
                    ],
                )
                assert all("error" in result for result in denied)
                write = ("edit_comment", args)
        elif not any(c["body"] == p["expected"]["comment"] for c in issue["comments"]):
            write = (
                "add_comment",
                dict(
                    issue_key=key,
                    comment=p["expected"]["comment"],
                    security_level=p["security_level"],
                ),
            )
        if write:
            (response,) = requests(task, [write])
            assert "result" in response
        if MODE == "lost-findings" and not task["recovery"]:
            raise SystemExit(1)
    elif stage == "question" and isinstance(task.get("question"), dict):
        saved["question"] = DISCLOSURE + task["question"]["reason"]
        log("question")
        evidence.update(discussion=task["question"]["discussion"])
    else:
        if stage == "jira":
            if p["parent"] and task.get("parent_key"):
                parent = json.loads((HOME / (p["parent"] + ".json")).read_bytes())
                assert parent["visibility"] == "90001" and parent["key"] == p["parent"]
            if saved and not saved["assignee"]:
                if MODE == "intervening":
                    saved["assignee"] = "teammate"
                    path.write_text(json.dumps(saved))
                else:
                    (reply,) = requests(
                        task, [("update_issue", dict(issue_key=key, assignee=p["recipient"]))]
                    )
                    assert "result" in reply
        if stage in ("question", "revision-question"):
            saved["question"] = p["expected"]["comment"]
            path.write_text(json.dumps(saved))
        if stage == "transition":
            saved["status"] = "Review"
            path.write_text(json.dumps(saved))
        if stage == "links":
            saved["blocks"] = p["expected"]["links"]
            path.write_text(json.dumps(saved))
        return complete(task)
    if stage != "findings":
        path.write_text(json.dumps(saved))
    result = {k: task[k] for k in ("stage", "run", "revision", "execution")}
    return dict(result, outcome="complete", evidence=evidence)


def history(home: Path, endpoint: str) -> list[list[JsonObject]]:
    from urllib.parse import unquote

    branch = unquote(
        endpoint.split("/heads/")[-1] if "/heads/" in endpoint else endpoint.split("head=")[1]
    ).split(":")[-1]
    if (home / "late-finding").exists():
        path = home / "signals"
        path.write_text(json.dumps(dict(json.loads(path.read_bytes()), findings=[91])))
    refs: list[JsonObject] = []
    for fork in home.glob("fork*"):
        head = subprocess.run(
            ["git", "rev-parse", "--verify", "refs/heads/" + branch],
            cwd=fork,
            capture_output=True,
            text=True,
        )
        if not head.returncode:
            refs.append(dict(ref="refs/heads/" + branch, object=dict(sha=head.stdout.strip())))
    if "/heads/" in endpoint:
        return [refs]
    matches: list[JsonObject] = []
    for path in home.glob("draft*.json"):
        d = json.loads(path.read_bytes())
        if d["branch"] != branch:
            continue
        matches.append(
            dict(
                html_url=d["pr"],
                state="open",
                draft=d["draft"],
                base=dict(ref=d["base"], repo=dict(full_name=d["destination"])),
                head=dict(sha=d["head"], ref=branch, repo=dict(full_name=d["push_target"])),
            )
        )
    if matches and (home / "duplicate-pr").exists():
        return [matches, [dict(matches[0], state="closed")]]
    return [matches]
