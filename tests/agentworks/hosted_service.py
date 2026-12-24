#!/usr/bin/env python3
"""Controlled GitHub, Actions, OpenShell and model responses."""

from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path

root = Path(sys.argv[0]).absolute().parent
home = Path.home()
name, args = Path(sys.argv[0]).name, sys.argv[1:]
registered = json.loads((root / "registered").read_bytes())
config = registered["config"]
failure = (root / "fault").read_text() if (root / "fault").exists() else ""
if name == "gh" and args[0] == "dispatch":
    for key in list(os.environ):
        if key.endswith(("_SECRET", "_TOKEN")):
            del os.environ[key]
assert "AGENTWORKS_WORKER_CLIENT_SECRET" not in os.environ
assert not any(k.startswith("AGENTWORKS_") and k.endswith("_TOKEN") for k in os.environ)
assert "OPENSHELL_OIDC_CLIENT_SECRET" not in os.environ or name == "openshell"
if not (name == "gh" and "--jq" in args):
    with (root / "history").open("a") as history:
        history.write(json.dumps([name, *args]) + "\n")


def reply(data: object) -> None:
    print(json.dumps(data))
    sys.exit()


if name == "curl":
    assert (
        args[0] == "-q" and args[-1] == "https://api.github.com/repos/openai/codex/releases/latest"
    )
    print((root / "latest.json").read_text())
    sys.exit()

if name == "openshell":
    assert (
        "OPENSHELL_GATEWAY_ENDPOINT" not in os.environ
        and "OPENSHELL_GATEWAY_INSECURE" not in os.environ
    )
    assert "OPENSHELL_GATEWAY" not in os.environ
    if args == ["--version"]:
        print("openshell 0.1.12-rhaiv.3")
        sys.exit()
    if args == ["gateway", "list", "-o", "json"]:
        assert os.environ["OPENSHELL_NO_BROWSER"] == "1"
        if failure == "malformed":
            print('{"sensitive":')
            sys.exit()
        row = dict(
            name=config["gateway"],
            endpoint="https://gateway.example.test",
            auth="oidc",
            active=False,
        )
        if failure == "unexpected-endpoint":
            row["endpoint"] = "https://sensitive.test"
        count = 0 if failure == "no-gateway" else 2 if failure == "duplicate" else 1
        reply(
            [dict(name="personal", endpoint="https://other.test", active=True, auth="oidc")]
            + [row] * count
        )
    if os.getenv("OPENSHELL_OIDC_CLIENT_SECRET"):
        import workspace_fixture

        workspace_fixture.handle(root, home, args, config, failure)


def dispatch(checkout: Path, key: str) -> str:
    import shutil
    import subprocess
    import tempfile

    import runner as actions_runner

    marker = root / "delivery-job"
    marker.unlink(missing_ok=True)
    if key != "schedule" and json.loads((checkout / key).read_bytes())["operation"] in (
        "submit",
        "validate",
        "revise",
        "retry",
        "resume",
    ):
        marker.touch()
    record = json.loads((root / ".config/agentworks/installation-11.json").read_bytes())
    (root / "registered").write_text(
        json.dumps(dict(config=record["config"], release=record["release"]))
    )
    with tempfile.TemporaryDirectory(dir=root) as runner:
        work = Path(runner) / "work"
        shutil.copytree(checkout, work)

        def git(*cmd: str) -> str:
            return subprocess.check_output(["git", *cmd], cwd=work, text=True).strip()

        git("init", "-q", "-b", "main")
        git("add", ".")
        git("-c", "user.email=dev@example.test", "-c", "user.name=dev", "commit", "-qm", "push")
        sha = git("rev-parse", "HEAD")
        (root / sha).write_text(key)
        shutil.copytree(checkout, root / "snapshots" / sha, dirs_exist_ok=True)
        scheduled = key == "schedule"
        event = "schedule" if scheduled else "push"
        workflow = ".github/workflows/agentworks" + ("-watch" if scheduled else "") + ".yml"
        count = root / "job-count"
        number = (int(count.read_text()) + 1) if count.exists() else 12
        count.write_text(str(number))
        source = (work / workflow).read_text()
        assert "runs-on: ubuntu-24.04" in source and "id-token: write" not in source
        assert "environment: agentworks-worker" in source
        assert source.index("AGENTWORKS_WORKER_CLIENT_SECRET") > source.index("- run: ")
        command = next(
            x.split("run: ")[1] for x in source.splitlines() if x.strip().startswith("- run: ")
        )
        actor = dict(login="dev", id=11)
        run = dict(
            id=number,
            run_attempt=1,
            head_branch="main",
            head_sha=sha,
            event=event,
            path=workflow,
            status="in_progress",
            repository=dict(id=22),
            head_repository=dict(id=22),
            actor=actor,
            triggering_actor=actor,
        )
        if failure == "wrong-actor":
            run["actor"] = dict(login="other", id=33)
        if failure == "wrong-ref":
            run["head_branch"] = "feature"
        if failure == "wrong-workflow":
            run["path"] = ".github/workflows/other.yml"
        if failure == "wrong-repo":
            run["repository"] = dict(id=33)
        if failure == "event":
            run["event"] = "workflow_dispatch"
        if failure == "retry":
            run["triggering_actor"] = dict(id=33, login="other")
        if failure == "stale":
            run["run_attempt"] = 2
        if failure == "revision":
            run["head_sha"] = "f" * 40
        if failure == "request":
            data = json.loads((work / key).read_bytes())
            (work / key).write_text(json.dumps(dict(data, installation="alternate")))
        if failure == "snapshot":
            (root / "snapshots" / sha / key).write_text("{}")
        if failure == "runtime":
            (work / "worker.json").write_text("{}")
        (root / "run").write_text(json.dumps(run))
        env = dict(
            os.environ,
            **actions_runner.access(event),
            HOME=runner,
            GITHUB_REPOSITORY="dev/agentworks-actions",
            GITHUB_ACTOR="dev",
            GITHUB_TRIGGERING_ACTOR="dev",
            GITHUB_SHA=sha,
            GITHUB_REF="refs/heads/main",
            GITHUB_RUN_ID=str(number),
            GITHUB_RUN_ATTEMPT="1",
            GITHUB_EVENT_NAME=event,
            APPROVED_SCHEDULE="*/15 * * * *",
            RUNNER_ENVIRONMENT="github-hosted",
            GITHUB_WORKFLOW_REF=f"dev/agentworks-actions/{workflow}@refs/heads/main",
            AGENTWORKS_RELEASE_SHA256=record["release"],
            AGENTWORKS_WORKER_CLIENT_SECRET={"denied": "", "rotated": "sensitive-rotated"}.get(
                failure, "sensitive-worker"
            ),
        )
        if (root / "advance").exists():
            from workspace_fixture import clock

            env["CLOCK"] = str(clock(root))
        actions_runner.launch(source, command, work, env)
        return sha


if name in ("openshell", "codex") and (
    (root / "delivery").exists() or (root / "delivery-job").exists()
):
    import service as service

if name == "gh":
    if args[0] == "dispatch":
        import re

        assert args[1] == "schedule" or re.fullmatch(r"requests/[a-f0-9]{32}\.json", args[1])
        print(dispatch(root / "checkout", args[1]))
        sys.exit()
    assert "AGENTWORKS_AUDIT_TOKEN" not in os.environ
    if "/contents/setup/evidence/" in args[1]:
        import base64

        import permissions_fixture

        state = json.loads((root / ".config/agentworks/installation-11.json").read_bytes())
        pin = Path(args[1]).stem
        controls = permissions_fixture.controls(root, state, failure)
        if failure == "missing-proof" or pin not in controls:
            raise SystemExit("gh: HTTP (HTTP 404)")
        raw = (
            b"{}"
            if failure == "proof-digest"
            else json.dumps(controls[pin], sort_keys=True).encode()
        )
        reply(dict(content=base64.b64encode(raw).decode(), sha="f" * 40))
    if "/environments/agentworks-worker" in args[1]:
        if os.getenv("GITHUB_EVENT_NAME"):
            assert os.environ["GH_TOKEN"] == "read-only"
        if "/variables/" in args[1]:
            variable = args[1].split("/")[-1]
            state = json.loads((root / ".config/agentworks/installation-11.json").read_bytes())
            if variable == "AGENTWORKS_CONTROLS":
                import permissions_fixture

                values = permissions_fixture.controls(root, state, failure)
                pins = {k: permissions_fixture.digest(v) for k, v in values.items()}
                reply(dict(name=variable, value=json.dumps(pins)))
            if variable == "AGENTWORKS_APP_REVIEW":
                now = int(float(os.getenv("CLOCK", time.time())))
                review = dict(
                    owner=11,
                    repository=22,
                    release=state["release"],
                    reviewed=now - 10,
                    expires=now if failure == "app-expired" else now + 3600,
                    writers=[42] if failure == "app-writer" else [],
                )
                reply(dict(name=variable, value=json.dumps(review)))
            if variable == "AGENTWORKS_RELEASE_SHA256":
                reply(
                    dict(
                        name=variable,
                        value="a" * 64 if failure == "release-drift" else state["release"],
                    )
                )
            if variable == "AGENTWORKS_RESTORE_SHA256":
                reply(
                    dict(
                        name=variable,
                        value=" ".join(state["releases"]) if failure != "withdrawn" else "",
                    )
                )
            if variable == "AGENTWORKS_TARGETS":
                import target_fixture

                reply(
                    dict(
                        name=variable,
                        value=json.dumps(target_fixture.evidence(root, state, failure)),
                    )
                )
            raise AssertionError(variable)
        if args[1].endswith("/deployment-branch-policies"):
            reply(dict(total_count=1, branch_policies=[dict(type="branch", name="main")]))
        reply(
            dict(
                name="agentworks-worker",
                can_admins_bypass=failure == "environment",
                deployment_branch_policy=dict(
                    protected_branches=False, custom_branch_policies=True
                ),
            )
        )
    if args == ["api", "user", "--jq", ".login"]:
        if failure == "unauthorized-canary":
            raise SystemExit("HTTP 403")
        print("other" if failure == "account" else "dev")
        sys.exit()
    if args[:1] == ["api"] and args[2:] == ["--jq", ".full_name"]:
        print("wrong/app" if failure == "destination" else args[1].removeprefix("repos/"))
        sys.exit()
    path = args[1]
    if not os.getenv("GITHUB_EVENT_NAME") or os.getenv("GH_TOKEN") == "read-only":
        import target_fixture

        metadata = target_fixture.metadata(root, path, failure)
        if metadata is not None and ("-X" in args and "--jq" not in args):
            reply(metadata)
    if path == "user":
        if failure == "login":
            print("sensitive", file=sys.stderr)
            sys.exit(1)
        if "--include" in args:
            print("HTTP/2.0 200 OK")
            print("X-OAuth-Scopes: repo" + ("" if failure == "scope" else ", workflow"))
            print()
        reply(dict(login="dev", id=11, type="User"))
    repo = root / "repo.json"
    if path == "repos/dev/agentworks-actions" and repo.exists():
        value = json.loads(repo.read_text())
        if "PATCH" in args:
            change = json.load(sys.stdin)
            assert change == dict(has_issues=True)
            value.update(change)
            repo.write_text(json.dumps(value))
        if failure == "changed-id":
            value["id"] += 1
        if failure == "changed-owner":
            value["owner"]["id"] += 1
        if failure == "fork":
            value["fork"] = True
        if failure == "public":
            value["private"] = False
        reply(dict(value, permissions=dict(admin=True, push=failure != "dispatch")))
    if path.endswith("/actions/workflows/agentworks.yml"):
        reply(
            dict(
                state="disabled_manually" if failure == "disabled" else "active",
                path=".github/workflows/agentworks.yml",
            )
        )
    if path.endswith("/actions/permissions"):
        reply(dict(enabled=failure != "settings", allowed_actions="all"))
    if path.endswith("/actions/permissions/workflow"):
        reply(dict(default_workflow_permissions="read", can_approve_pull_request_reviews=False))
    if path.endswith("/collaborators") and failure == "writer":
        reply([[], [dict(login="other", permissions=dict(push=True))]])
    if path.endswith("/invitations") and failure == "invitation":
        reply([[dict(id=77)]])
    if path.endswith("/keys") and failure == "key":
        reply([[dict(read_only=False)]])
    if "/git/trees/" in path and failure in ("symlink", "truncated"):
        reply(
            dict(
                truncated=failure == "truncated",
                tree=[dict(path="factory.json", mode="120000", type="blob", sha="a" * 40)],
            )
        )
    if path == "user/repos":
        body = json.load(sys.stdin)
        repo = root / "repo.json"
        assert not repo.exists() and body["private"] and body["auto_init"]
        (root / "checkout").mkdir()
        created = dict(
            id=22,
            private=True,
            fork=False,
            description=body["description"],
            owner=dict(login="dev", type="User", id=11),
            default_branch="main",
            has_issues=body["has_issues"],
        )
        repo.write_text(json.dumps(created))
        if failure == "lost-create":
            sys.exit(1)
        reply(created)
    if (
        failure == "interrupted-install"
        and "PUT" in args
        and path.endswith("/agentworks/actions.py")
    ):
        sys.exit(1)
    # Delivery regressions can dispatch concurrent, interrupted or replayed jobs.
    if (root / "delivery").exists() and ("/actions/runs/" in path or "/contents/requests/" in path):
        import service as service
    if "/actions/runs/" in path and path.endswith("/jobs"):
        import runner as actions_runner

        reply(actions_runner.running(json.loads((root / "run").read_bytes()), failure))
    if "/actions/runs/" in path:
        reply(json.loads((root / "run").read_bytes()))
    if "/contents/requests/" in path and "PUT" in args:
        if failure == "before-request":
            sys.exit(1)
        import base64

        checkout = root / "checkout"
        key = path.split("/contents/")[1]
        (checkout / "requests").mkdir(exist_ok=True)
        body = json.load(sys.stdin)
        if (checkout / key).exists():
            print("gh: simulated error (HTTP 409)", file=sys.stderr)
            sys.exit(1)
        (checkout / key).write_bytes(base64.b64decode(body["content"]))
        if (root / "request").is_fifo():
            (root / "request").write_text(key)
            sha = (root / "reply").read_text().strip()
            assert sha
        else:
            sha = dispatch(checkout, key)
        if failure == "lost-dispatch":
            sys.exit(1)
        reply(dict(commit=dict(sha=sha)))
    os.environ["HOME"] = str(root)
    import service as service

if name == "docker":
    import shutil

    import registry_fixture

    registry_fixture.handle(root, name, args, failure)
    if args == ["info"] or args == ["rm", "0123456789abcdef"]:
        sys.exit()
    if args == ["create", "quay.io/opendatahub/odh-openshell-cli@sha256:" + "b" * 64, "true"]:
        print("0123456789abcdef")
        sys.exit()
    if args[:2] == ["cp", "0123456789abcdef:/usr/local/bin/openshell"]:
        shutil.copyfile(root / ".local/share/agentworks/bin/openshell", args[2])
        sys.exit()
if name == "openshell":
    import sandbox_fixture

    sandbox_fixture.handle(root, args, config, failure, delivery=False)

if name == "codex":
    import subprocess

    import worker_service

    if args == ["mcp", "get", "jira", "--json"]:
        assert "JIRA_ACCESS_TOKEN" not in os.environ
        assert os.environ["JIRA_API_TOKEN"].startswith("openshell:resolve:env:")
        if (root / "native").exists():
            sys.exit(subprocess.run([(root / "native").read_text(), *args]).returncode)
        server = worker_service.registration()
        if failure == "mcp-cwd":
            server["transport"]["cwd"] = "/sandbox/product"
        if failure == "disabled-mcp":
            server["enabled"] = False
        reply(server)
    assert args[args.index("--sandbox") + 1] == "read-only" and "--json" in args
    task = json.load(sys.stdin)
    worker_service.log_worker(root, task, Path(os.environ["CODEX_HOME"]))
    assert task["commands"] == ["gh api user --jq .login", "gh api repos/team/app --jq .full_name"]
    if (root / "native").exists():
        from acceptance.loopback import Reply, Request, run

        settings = home / ".codex/config.toml"
        settings.write_text(settings.read_text().replace("/opt/jira", str(root / "jira")))

        def respond(body: Request) -> Reply:
            calls = [
                item
                for item in body["input"]
                if item["type"] == "function_call_output" and "output" in item
            ]
            if len(calls) < len(task["commands"]):
                return "command", task["commands"][len(calls)]
            if len(calls) == 2:
                return "mcp", "get_projects"
            return "message", "Done"

        p = run([(root / "native").read_text(), *args], respond, stdin=json.dumps(task))
        with (root / "native-events").open("a") as log:
            for line in p.stdout.splitlines():
                event = json.loads(line)
                if event["type"] == "item.completed" and event["item"]["type"] in (
                    "command_execution",
                    "mcp_tool_call",
                ):
                    print(line, file=log)
        print(p.stdout, end="")
        sys.exit(p.returncode)
    if failure == "prose":
        reply(dict(type="item.completed", item=dict(type="agent_message", text="dev team/app")))
    if failure == "startup":
        print("sensitive", file=sys.stderr)
        sys.exit(1)
    reply(worker_service.probe(task, failure))
raise AssertionError(sys.argv)
