"""Simulated Jira and worker actions against actual Git worktrees."""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from agentworks.contracts import JsonObject
import json
import subprocess
from pathlib import Path

from bug_worker import HOME, PRODUCT, git, log


def checkout(url: str) -> None:
    number = url.split("/")[-1]
    if number == "42":
        number = {"app": "1", "site": "2"}[url.split("/")[-3]]
    draft = json.loads((HOME / ("draft" + number + ".json")).read_bytes())
    assert url == draft["pr"]
    subprocess.run(["git", "fetch", "-q", HOME / ("fork" + number), draft["branch"]], check=True)
    subprocess.run(["git", "checkout", "-q", "--detach", "FETCH_HEAD"], check=True)


def complete(task: JsonObject) -> JsonObject:
    result = {k: task[k] for k in ("stage", "run", "revision", "execution")}
    stage = task["stage"]
    if stage != "draft":
        log(stage, execution=task["execution"], item=task.get("item", {}).get("id"))
    if (HOME / "journey").exists():
        from acceptance.simulations.journey_worker import respond

        response = respond(task)
        if response is not None:
            return dict(result, outcome="complete", evidence=response)
    if stage == "revision-question":
        key = task["issue"]["key"]
        return dict(
            result,
            outcome="wait",
            evidence=dict(
                affected=[key],
                needed="Reply on Jira",
                discussion="https://jira.invalid/browse/" + key,
                reason=task["question"],
            ),
        )
    if stage == "close-pr":
        assert (HOME / "close-pr").exists()
        assert task["jira_evidence"]["pr"] == task["draft"]["pr"]
        (file,) = [
            path
            for path in HOME.glob("draft*.json")
            if json.loads(path.read_bytes())["pr"] == task["draft"]["pr"]
        ]
        file.write_text(json.dumps(dict(json.loads(file.read_bytes()), state="closed")))
        log("closed")
        return dict(
            result,
            outcome="complete",
            evidence=dict(pr=task["draft"]["pr"], key=task["issue"]["key"], closed=True),
        )
    if stage == "answer":
        if (HOME / "close-pr").exists():
            return dict(
                result,
                outcome="complete",
                evidence=dict(
                    answer="close only the PR",
                    discussion=task["blocker"]["discussion"],
                    verified=True,
                ),
            )
        if (HOME / "decision").exists():
            return dict(result, outcome="wait", evidence={})
        return dict(
            result,
            outcome="complete",
            evidence=dict(
                answer="Use the new field", discussion=task["blocker"]["discussion"], verified=True
            ),
        )
    if stage in ("Spec", "Standards"):
        return dict(
            result,
            outcome="complete",
            evidence=dict(reviewed=task["assignment"]["reviewed"], findings=[]),
        )
    item = task["item"]
    plan = json.loads(Path(task["files"]["tickets.json"]).read_bytes())
    if item["id"].endswith("-followup"):
        assert "Test both removal and preservation" in item["outcome"]
        assert task["clarifications"][0]["answer"] == "approve follow-up"
        number = 12
    else:
        number = 10 + [row["id"] for row in plan].index(item["id"])
    project = "UI" if item["target"] == "team/site" else "ENG"
    if task.get("playground"):
        project = "LAB"
        number = int((HOME / "sequence").read_text())
    key = task.get("issue", {}).get("key", f"{project}-{number}")
    issue = HOME / (key + ".json")
    checks = dict.fromkeys(item["required_checks"], "passed")
    if stage == "jira":
        if (
            item["id"] == "library"
            and (HOME / "project").exists()
            and not task.get("clarifications")
        ):
            return dict(
                result,
                outcome="wait",
                evidence=dict(reason="Project", affected=["library"], needed="Supply project"),
            )
        if issue.exists() and task.get("recovery"):
            saved = json.loads(issue.read_bytes())
            assert task.get("saved_key") == saved["key"] and task["reference"] == saved["reference"]
            log("recovered", key=key)
            return dict(result, outcome="complete", evidence=saved)
        log("create", key=key)
        assert not issue.exists()
        value = dict(
            key=key,
            project=project,
            type=item["type"],
            priority="Normal",
            visibility="90001",
            activity="Quality",
            activity_reason="Technical work",
            points=1,
            assignee="developer",
            links=[],
            parent=task.get("parent_key", item.get("epic")),
            fields_verified=True,
            reference=task["reference"],
            grade="A",
            grades=["A"],
            duplicates_checked=True,
            disclosure_verified=True,
        )
        if item["id"] == "second" and (HOME / "duplicate-key").exists():
            value.update(key="ENG-11")
        issue.write_text(json.dumps(value))
        evidence = json.loads(issue.read_bytes())
        if task.get("playground"):
            issue.write_text(
                json.dumps(
                    dict(
                        value,
                        title=item["title"],
                        label=task["permission"]["label"],
                        playground=task["permission"]["playground"],
                    )
                )
            )
        if (HOME / "unverified").exists():
            return dict(
                result,
                outcome="wait",
                evidence=dict(
                    key=key, affected=[key], reason="Visibility", needed="Verify visibility"
                ),
            )
    elif stage == "prepare":
        git("config", "user.name", "Developer")
        git("config", "user.email", "dev@example.invalid")
        git(
            "remote",
            "add",
            item["push_remote"],
            "https://github.com/" + item["push_target"] + ".git",
        )
        git("switch", "--detach", "origin/" + item["base"])
        evidence = dict(
            key=key,
            status="In Progress",
            start=git("rev-parse", "HEAD"),
            push_remote=item["push_remote"],
        )
        if (HOME / "verified-bug").exists():
            before = subprocess.check_output(
                ["python3", "pages.py", "11", "10"], cwd=PRODUCT, text=True
            )
            evidence.update(cause="Dropped partial page", before=before.strip())
    elif stage == "regression":
        after = subprocess.check_output(["python3", "pages.py", "11", "10"], cwd=PRODUCT, text=True)
        evidence = dict(
            key=key,
            tested=git("rev-parse", "HEAD"),
            after=after.strip(),
            correction="Round up",
            regression="python3 pages.py 11 10",
        )
    elif stage == "question" or (stage == "release" and not (HOME / "installable").exists()):
        return dict(
            result,
            outcome="wait",
            evidence=dict(
                affected=[key],
                needed="Reply on Jira",
                discussion="https://jira.invalid/browse/" + key,
                reason="Waiting for 1.4.2",
            ),
        )
    elif stage == "decision":
        evidence = dict(
            key=key,
            answer="Use PR 8",
            decision="replace",
            verified=True,
            replacement="https://github.com/team/app/pull/8",
        )
    elif stage == "release":
        evidence = dict(
            key=key,
            merge="a" * 40,
            package="tool",
            version="1.4.2",
            command="install tool",
            installed=True,
            contains_change=True,
        )
    elif stage == "links":
        if (HOME / "interrupt-links").exists():
            raise SystemExit(1)
        log("blocks", keys=list(task["prerequisites"]))
        evidence = dict(
            key=key,
            prerequisites=task["prerequisites"],
            links_verified=True,
            disclosure_verified=True,
        )
    elif stage == "transition":
        evidence = dict(
            key=key, status="Code Review" if (HOME / "wrong-transition").exists() else "Review"
        )
    elif stage in ("contribute", "resolve"):
        import time

        directory = Path(task["directory"]).resolve()

        def local(*args: str) -> str:
            return git("-C", str(directory), *args)

        start = task["start"]
        name = item["id"]
        present = [x for x in ("alpha", "beta") if (directory / x).exists()]
        log("work", directory=str(directory), name=name, start=start, present=present)
        if name in ("alpha", "beta") and not task.get("thread") and stage != "resolve":
            (HOME / (name + "-started")).touch()
            for _ in range(100):
                if len(list(HOME.glob("*-started"))) == 2:
                    break
                time.sleep(0.03)
            else:
                raise AssertionError("Sub-tasks must run concurrently")
        if (HOME / "verified-bug").exists():
            from pagination import FIX

            (directory / "pages.py").write_text(FIX)
            local("commit", "-as", "-m", "Include the last partial page")
        elif stage == "resolve":
            assert not task.get("thread") and task["conflict"]["files"] == ["commands.txt"]
            assert "<<<<<<<" in (directory / "commands.txt").read_text()
            (directory / "commands.txt").write_text("alpha\nbeta\n")
            local("add", "commands.txt")
            local("commit", "-s", "-m", "Preserve both commands")
        elif task.get("thread"):
            try:
                local("merge", "--no-edit", start)
            except subprocess.CalledProcessError:
                files = local("diff", "--name-only", "--diff-filter=U").splitlines()
                return dict(
                    result, outcome="conflict", evidence=dict(key=key, start=start, files=files)
                )
        else:
            path = "commands.txt" if (HOME / "conflicting").exists() else name
            (directory / path).write_text(
                (
                    item["outcome"]
                    if task.get("reason") and not (HOME / "journey").exists()
                    else name
                )
                + "\n"
            )
            local("add", path)
            local("commit", "-s", "-m", name)
        if name == "alpha" and (HOME / "missing-checks").exists():
            checks = {}
        local("diff", "--check", start, "HEAD")
        if stage == "resolve" and (HOME / "journey").exists():
            assert (directory / "commands.txt").read_text() == "alpha\nbeta\n"
            log("combined", head=local("rev-parse", "HEAD"), revision=task["revision"])
        evidence = dict(
            key=key,
            start=start,
            tested=local("rev-parse", "HEAD"),
            status="In Progress",
            checks=checks,
        )
    elif stage == "implement":
        if item["id"] == "denied" and (HOME / "denied").exists():
            return dict(
                result,
                outcome="denied",
                evidence=dict(
                    affected=[key], reason="Permission denied", needed="Restore access and Retry"
                ),
            )
        if item["id"] == "decision" and (HOME / "decision").exists():
            return dict(
                result,
                outcome="wait",
                evidence=dict(
                    affected=[key],
                    reason="Decision",
                    discussion="https://jira.invalid/browse/" + key,
                    needed="Answer on Jira",
                ),
            )
        assert "$tdd" in task["goal"]
        git("config", "user.name", "Developer")
        git("config", "user.email", "dev@example.invalid")
        git("switch", "-qc", item["branch"])
        start = git("rev-parse", "HEAD")
        git(
            "remote",
            "add",
            item["push_remote"],
            "https://github.com/" + item["push_target"] + ".git",
        )
        if task.get("playground"):
            from acceptance.playground.change import repair

            repair(PRODUCT, task["playground"]["scenario"])
        else:
            (PRODUCT / item["id"]).write_text(item["outcome"] + "\n")
        if item["id"] == "client" and (HOME / "pause-client").exists():
            import time

            (HOME / "pause-client").rename(HOME / "client-started")
            for _ in range(1200):
                if (HOME / "release-client").exists():
                    break
                time.sleep(0.05)
            (HOME / "old-result").touch()
        git("add", "." if task.get("playground") else item["id"])
        git(
            "commit",
            "-s",
            "-m",
            item["title"],
            "-m",
            f"Jira: {key}\nCo-authored with agentworks AI agents",
        )
        git("diff", "--check", start, "HEAD")
        evidence = dict(
            key=key,
            start=start,
            tested=git("rev-parse", "HEAD"),
            branch=item["branch"],
            base=item["base"],
            destination=item["target"],
            push_remote=item["push_remote"],
            push_target=item["push_target"],
            checks=checks,
            status="In Progress",
        )
    elif stage == "verify":
        for command in checks:
            if command not in {
                "git diff --check HEAD^ HEAD",
                "git status --porcelain",
                "python3 -m unittest test_pages.Pagination.test_page_count",
                "python3 -B -m unittest test_tasks.TaskList.test_missing",
            }:
                raise ValueError("Unchecked fixture command")
            subprocess.run(command.split(), cwd=PRODUCT, check=True)
        evidence = dict(
            key=key,
            start=task["implementation"]["tested"],
            tested=git("rev-parse", "HEAD"),
            checks=checks,
            documentation="No changes",
            findings="Verified",
            findings_verified=True,
            disclosure_verified=True,
            commits_verified=True,
            full_diff_verified=True,
        )
    elif stage == "draft":
        number -= 9
        fork = HOME / f"fork{number}"
        branch = item["branch"]
        head = subprocess.check_output(["git", "rev-parse", branch], cwd=fork, text=True).strip()
        assert head == task["verification"]["tested"]
        evidence = dict(
            key=key,
            base=item["base"],
            destination=item["target"],
            branch=branch,
            push_remote=item["push_remote"],
            push_target=item["push_target"],
            checks=checks,
            tested=head,
            head=head,
            pr=f"https://github.com/{item['target']}/pull/{number}",
            jira_link_verified=True,
            disclosure_verified=True,
            draft_verified=True,
        )
        if (HOME / "same-number").exists():
            evidence["pr"] = f"https://github.com/{item['target']}/pull/42"

        body = "Co-authored with agentworks AI agents.\n\nhttps://jira.invalid/browse/" + key
        (HOME / f"draft{number}.json").write_text(
            json.dumps(dict(evidence, draft=True, title=item["title"], body=body))
        )
        if (HOME / "journey").exists():
            log("draft-open", execution=task["execution"], **evidence)
            if item["id"] == "library":
                raise SystemExit(1)
    elif stage == "handoff":
        saved = json.loads(issue.read_bytes())
        assert saved["links"] == [task["draft"]["pr"]]
        if not saved["comments"]:
            saved.update(comments=[task["checks"]["body"]], status="Review")
            issue.write_text(json.dumps(saved))
            if item["id"] == "site":
                raise SystemExit(1)
        evidence = dict(
            key=key,
            pr=saved["links"][0],
            comment=f"https://jira.invalid/browse/{key}#comment-7",
            verified=True,
            no_blockers=True,
            body=saved["comments"][0],
            status=saved["status"],
            tested=task["checks"]["head"],
        )
    elif stage == "review":
        evidence = dict(
            reviewed=git("rev-parse", "HEAD"),
            base=git("merge-base", "origin/" + item["base"], "HEAD"),
            issues=[key] + [r["issue"]["key"] for r in task.get("children", {}).values()],
            standards=["AGENTS.md"],
            scope=Path(task["files"]["tickets.json"]).read_text(),
            diff_verified=True,
            link_verified=True,
        )
        log("scope", issues=evidence["issues"])
        return dict(result, outcome="launch", evidence=evidence)
    elif stage == "assess":
        head = git("rev-parse", "HEAD")
        evidence = dict(
            key=key, reviewed=head, start=head, tested=head, decisions=[], checks=checks
        )
    elif stage == "review-post":
        (file,) = [
            path
            for path in HOME.glob("draft*.json")
            if json.loads(path.read_bytes())["pr"] == task["draft"]["pr"]
        ]
        saved = json.loads(file.read_bytes())
        saved["comments"] = [task["review"]["body"]]
        file.write_text(json.dumps(saved))
        evidence = dict(
            comment=task["draft"]["pr"] + "#issuecomment-2",
            head=task["permission"]["tested"],
            body=task["review"]["body"],
            description_verified=True,
            findings_verified=True,
            disclosure_verified=True,
        )
    else:
        raise AssertionError(stage)
    return dict(result, outcome="complete", evidence=evidence)
