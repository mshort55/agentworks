#!/usr/bin/env python3
"""Offline command doubles shared by the laptop and disposable Actions runner."""

from __future__ import annotations

import base64
import hashlib
import json
import os
import sys
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from typing import Never

    from agentworks.contracts import JsonObject


HOME = Path(sys.argv[0]).absolute().parent
if Path(sys.argv[0]).name == "git":
    if sys.argv[1:] == ["rev-parse", "HEAD"] and Path.cwd() == HOME / "checkout":
        print(os.environ["GITHUB_SHA"])
        sys.exit()
    os.execv("/usr/bin/git", sys.argv)


args = sys.argv[1:]
name = Path(sys.argv[0]).name


def reply(body: object) -> Never:
    if body is not None:
        print(json.dumps(body))
    sys.exit(0)


def error(status: int) -> Never:
    print(f"gh: simulated error (HTTP {status})", file=sys.stderr)
    sys.exit(1)


def github() -> None:
    if args[:2] == ["repo", "clone"]:
        import subprocess

        if args[2] == "dev/app":
            assert args[3:] == ["product", "--", "--single-branch", "--branch", "fix/pages"]
            if not (HOME / "fork").exists():
                error(404)
            subprocess.run(
                ["git", "clone", "-q", "-b", "fix/pages", HOME / "fork", "product"], check=True
            )
            subprocess.run(
                [
                    "git",
                    "-C",
                    "product",
                    "remote",
                    "set-url",
                    "origin",
                    "https://github.com/dev/app.git",
                ],
                check=True,
            )
            sys.exit()
        source = {
            "team/app": "product",
            "team/site": "site",
            "dev/agentworks-playground": "product",
        }[args[2]]
        assert args[3:] == ["product"]
        subprocess.run(["git", "clone", "-q", str(HOME / source), "product"], check=True)
        sys.exit()
    if args[:2] == ["pr", "checkout"]:
        import subprocess

        import pagination as bug

        if (HOME / "tickets.json").exists():
            from plan_worker import checkout

            checkout(args[2])
            sys.exit()
        assert args[2:] == [bug.DRAFT, "--detach"]
        subprocess.run(["git", "fetch", "-q", HOME / "fork", bug.BRANCH], check=True)
        subprocess.run(["git", "checkout", "-q", "--detach", "FETCH_HEAD"], check=True)
        sys.exit()
    assert args[0] == "api"
    path = args[1]
    method = args[args.index("-X") + 1] if "-X" in args else "GET"
    body: JsonObject | None = json.load(sys.stdin) if "--input" in args else None
    repo = HOME / "repo.json"
    if not repo.exists():
        error(404)
    root = "repos/dev/agentworks-actions"
    if path == "repos/dev/app":
        parent = "other/app" if (HOME / "wrong-parent").exists() else "team/app"
        reply(dict(full_name="dev/app", fork=True, parent=dict(full_name=parent)))
    if "/git/matching-refs/" in path or "/pulls?state=all" in path:
        assert "--paginate" in args and "--slurp" in args
        from role_service import history

        reply(history(HOME, path))
    if path == "graphql" or path.startswith(
        ("repos/team/app", "repos/team/site", "repos/dev/agentworks-playground")
    ):
        if body is not None and (path != "graphql" or "mutation" in body["query"]):
            from role_service import providers

            if "github-write" not in providers(Path.cwd()):
                error(403)
            operation = (
                "promotion"
                if path == "graphql"
                else "rerun"
                if path.endswith("/rerun")
                else "notice"
            )
            assert Path("role").read_text() == operation
        from source_service import respond

        reply(respond(path, body))
    if path.startswith(root + "/actions/workflows/agentworks-watch.yml"):
        schedule = HOME / "schedule"
        if method == "PUT":
            schedule.write_text("active" if path.endswith("/enable") else "disabled_manually")
        reply(dict(state=schedule.read_text() if schedule.exists() else "active"))
    assert path.startswith(root)
    if body is None:
        body = dict[str, object]()
    if path.startswith(root + "/issues"):
        if (HOME / "issue-outage").exists():
            error(503)
        issues = HOME / "issues.json"
        rows: list[JsonObject] = json.loads(issues.read_bytes()) if issues.exists() else []
        suffix = path[len(root + "/issues/") :].split("/")
        if suffix[0].isdigit():
            issue = rows[int(suffix[0]) - 1]
            if method == "PATCH":
                if (HOME / "deny-close").exists():
                    error(403)
                issue.update(body)
                issues.write_text(json.dumps(rows))
            if suffix[-1] == "comments":
                if method == "POST":
                    if (HOME / "deny-comment").exists():
                        error(403)
                    index = len(issue["comments"]) + 1
                    comment = dict(
                        body,
                        user=issue["user"],
                        html_url=issue["html_url"] + f"#issuecomment-{index}",
                    )
                    issue["comments"].append(comment)
                    issues.write_text(json.dumps(rows))
                    if (HOME / "lost-comment").exists():
                        error(503)
                    reply(comment)
                reply([issue["comments"]])
            reply(issue)
        if method == "POST":
            number = len(rows) + 1
            issue: JsonObject = dict(
                body,
                state="open",
                comments=[],
                number=number,
                user=dict(login="github-actions[bot]"),
                html_url=f"https://github.com/dev/agentworks-actions/issues/{number}",
            )
            rows.append(issue)
            issues.write_text(json.dumps(rows))
            if (HOME / "lost-notice").exists():
                error(503)
            reply(issue)
        if "--paginate" in args:
            reply([rows])
        reply(rows[int(path.split("/")[-1]) - 1])
    if path.startswith(root + "/collaborators"):
        rows = [{"login": "dev", "permissions": {"push": True}}]
        reply([rows])
    if path in (root + "/keys", root + "/invitations"):
        empty: list[JsonObject] = []
        reply([empty])
    if path.startswith(root + "/git/trees/"):
        checkout = HOME / "checkout"
        tree: list[JsonObject] = []
        for item in checkout.rglob("*"):
            if item.is_file():
                content = item.read_bytes()
                sha = hashlib.sha1(f"blob {len(content)}\0".encode() + content).hexdigest()
                tree.append(
                    dict(
                        path=str(item.relative_to(checkout)),
                        sha=sha,
                        type="blob",
                        mode="120000" if item.is_symlink() else "100644",
                    )
                )
        reply(dict(tree=tree))
    if path.startswith(root + "/contents/"):
        key = path.split("/contents/")[1].split("?")[0]
        checkout = HOME / "checkout"
        if "?ref=" in path:
            checkout = HOME / "snapshots" / path.split("?ref=")[-1]
        target = checkout / key
        if key.startswith(("writers/", "runs/")):
            import fcntl

            lock = (HOME / "writers-lock").open("a")
            fcntl.flock(lock, fcntl.LOCK_EX)
        old = hashlib.sha1(target.read_bytes()).hexdigest() if target.exists() else None
        if method == "GET":
            if key.startswith(("runs/", "validations/")) and (HOME / "crashed").exists():
                (HOME / "crashed").unlink()
                error(503)
            if not old:
                error(404)
            reply(dict(sha=old, content=base64.b64encode(target.read_bytes()).decode()))
        assert method == "PUT"
        if old != body.get("sha"):
            error(409)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(base64.b64decode(body["content"]))
        sha = hashlib.sha1(target.read_bytes()).hexdigest()
        if key.startswith("requests/") and not (HOME / "offline").exists():
            workflow = checkout / ".github/workflows/agentworks.yml"
            command = next(
                x.split("run: ")[1]
                for x in workflow.read_text().splitlines()
                if x.strip().startswith("- run: ")
            )
            from runner import job, launch

            env = dict(job(os.environ), GITHUB_SHA=sha)
            import shutil

            shutil.copytree(checkout, HOME / "snapshots" / sha, dirs_exist_ok=True)
            (HOME / sha).write_text(key)
            launch(workflow.read_text(), command, checkout, env)
        if key.startswith("requests/") and (HOME / "lost-receipt").exists():
            (HOME / "lost-receipt").unlink()
            error(503)
        reply(dict(commit=dict(sha=sha)))
    if path.startswith(root + "/actions/runs/"):
        if path.endswith("/12") and (HOME / "origin").exists():
            origin = json.loads((HOME / "origin").read_bytes())["workflow_run"]
            if (HOME / "retried").exists():
                origin["run_attempt"] += 1
            reply(origin)
        if path.endswith("/jobs"):
            from runner import running

            fault = HOME / "fault"
            reply(
                running(
                    dict(
                        id=int(os.environ["GITHUB_RUN_ID"]),
                        run_attempt=int(os.environ["GITHUB_RUN_ATTEMPT"]),
                        head_sha=os.environ["GITHUB_SHA"],
                    ),
                    fault.read_text() if fault.exists() else "",
                )
            )
        if "/attempts/" not in path:
            actor = dict(login="dev", id=11)
            reply(
                dict(
                    id=int(os.environ["GITHUB_RUN_ID"]),
                    run_attempt=int(os.environ["GITHUB_RUN_ATTEMPT"]),
                    actor=actor,
                    triggering_actor=actor,
                    status="in_progress",
                    repository=dict(id=22),
                    head_repository=dict(id=22),
                    head_branch="main",
                    event=os.environ["GITHUB_EVENT_NAME"],
                    head_sha=os.environ["GITHUB_SHA"],
                    path=os.environ["GITHUB_WORKFLOW_REF"]
                    .split("agentworks-actions/")[1]
                    .split("@")[0],
                )
            )
        saved = HOME / "origin"
        origin: JsonObject = (
            json.loads(saved.read_bytes())["workflow_run"] if saved.exists() else {}
        )
        reply(dict(origin, status=(HOME / "previous").read_text()))
    if path.startswith(root + "/commits/"):
        key = (HOME / path.split("/")[-1]).read_text()
        reply(dict(files=[dict(filename=key, status="added")]))
    raise AssertionError(path)


if name == "gh":
    github()
if name == "openshell":
    import sandbox_fixture

    config = json.loads((HOME / "checkout/factory.json").read_bytes())
    sandbox_fixture.handle(HOME, args, config, "", delivery=True)
if name == "codex":
    if args[:2] == ["mcp", "get"] and args[-1] == "--json":
        import worker_service

        reply(worker_service.registration(args[2]))
    assert args[0] == "exec"
    if "--ephemeral" not in args:
        import uuid

        assert "--json" in args
        thread = args[args.index("resume") + 1] if "resume" in args else str(uuid.uuid4())
        print(json.dumps(dict(type="thread.started", thread_id=thread)))
    task = json.load(sys.stdin)
    import worker_service

    worker_service.log_worker(HOME, task, Path(os.environ["CODEX_HOME"]))
    if task["stage"] == "setup":
        assert "read-only" in args and "Jira MCP" in task["goal"]
        reply(worker_service.probe(task))
    import role_service

    role_service.execute(HOME, task, args)
    if task["stage"] != "validate":
        if task.get("permission") or task["stage"] in ("Spec", "Standards", "answer"):
            assert "read-only" in args
        else:
            assert "workspace-write" in args
        if "OFFLINE_CODEX" in os.environ and task["stage"] in ("implement", "verify"):
            from controlled_delivery import execute

            execute(args, task)
        if (HOME / "tickets.json").exists():
            from plan_worker import complete
        else:
            from bug_worker import complete
        if task.get("permission", {}).get("kind") == "jira":
            from role_service import jira_task

            result = jira_task(task, complete)
        else:
            result = complete(task)
        Path(args[args.index("-o") + 1]).write_text(json.dumps(result))
        sys.exit()
    assert "read-only" in args
    if task["stage"] == "validate":
        assert "entire" in task["goal"] and "No writes" in task["goal"]
        if (HOME / "expire-delivery").exists():
            (HOME / "fault").write_text("stale-jira")
        drift = HOME / "after-validation"
        if drift.exists():
            drift.rename(HOME / "target-fault")
        if task["plans"] == ["tickets.json"]:
            if task.get("previous_files") and (HOME / "pause-draft").exists():
                import time

                (HOME / "resume-push").touch()
                for _ in range(200):
                    if (HOME / "old-push-attempt").exists():
                        break
                    time.sleep(0.01)
            if (HOME / "crash-validation").exists():
                (HOME / "crash-validation").rename(HOME / "crashed")
            result = {k: task[k] for k in ("stage", "run", "revision", "execution")}
            items = json.loads(Path(task["files"]["tickets.json"]).read_bytes())
            if pg := task.get("playground"):
                items[0].update(base=pg["base"], branch=f"change/{pg['run']}/{pg['scenario']}")
            result.update(outcome="complete", evidence=dict(examined=["tickets.json"], items=items))
            Path(args[args.index("-o") + 1]).write_text(json.dumps(result))
            sys.exit()
        assert task["targets"] == ["team/app"]
        failure = HOME / "failure"
        if failure.exists():
            value = failure.read_text()
            if value == "lost":
                failure.write_text("recovered")
            if value in ("lost", "twice"):
                sys.exit(1)
            if value == "denied":
                print("PermissionDenied", file=sys.stderr)
                sys.exit(1)
            if value == "prose":
                Path(args[args.index("-o") + 1]).write_text("All good!")
                sys.exit()
        if (HOME / "crash").exists():
            (HOME / "crash").rename(HOME / "crashed")
        (path,) = task["plans"]
        text = Path(task["files"][path]).read_bytes()
        issue: JsonObject = dict(
            title="Fix redraw",
            outcome="Renders once",
            target="team/app",
            pr="Single draft",
            depends_on=[],
            type="Bug",
            key="ENG-42",
            verified=True,
        )
        result = {k: task[k] for k in ("stage", "run", "revision", "execution")}
        result.update(outcome="complete", evidence=dict(examined=[path], items=[issue]))
        if path == "plan.md":
            import pagination as bug

            assert text.decode().startswith(bug.PLAN)
            assert Path(task["files"]["spec.md"]).read_text() == bug.SPEC
            result["evidence"]["examined"] = list(task["files"])
            instructions = (HOME / "product/AGENTS.md").read_text()
            assert "required_checks" in task["goal"]
            assert (
                "Run python3 -m unittest test_pages.Pagination.test_page_count before publication"
                in instructions
            )
            issue.update(
                title=bug.TITLE,
                outcome="11 10 gives 2",
                pr=bug.PLAN,
                base="main",
                push_target=bug.FORK,
                branch=bug.BRANCH,
                required_checks=["python3 -m unittest test_pages.Pagination.test_page_count"],
            )
            if task.get("previous_files"):
                issue["outcome"] += ", also test 1 10"
            if b"Reuse" not in text:
                del issue["key"]
        elif text != b"Approved Bug ENG-42" or task["delivery_enabled"]:
            assert "wait" in task["goal"]
            result.update(
                outcome="wait",
                evidence=dict(
                    reason="missing scope or ordering",
                    affected=["team/app"],
                    needed="approved breakdown or clarification",
                ),
            )
        Path(args[args.index("-o") + 1]).write_text(json.dumps(result))
        sys.exit()
raise AssertionError(sys.argv)
