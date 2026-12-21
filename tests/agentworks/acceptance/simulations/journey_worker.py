"""Controlled worker replies for the two-repository delivery exercise."""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from agentworks.contracts import JsonObject
import json
import subprocess
from pathlib import Path

from bug_worker import DISCLOSURE, HOME, PRODUCT, git, log


def prepare(item: JsonObject) -> None:
    git("config", "user.name", "Developer")
    git("config", "user.email", "dev@example.invalid")
    git("switch", "-qc", item["branch"])
    git("remote", "add", item["push_remote"], "https://github.com/" + item["push_target"] + ".git")


def commit(key: str, message: str) -> None:
    git("add", ".")
    git("commit", "-s", "-m", message, "-m", f"Jira: {key}\nCo-authored with agentworks AI agents")


def tests(item: JsonObject) -> dict[str, str]:
    for command in item["required_checks"]:
        if command not in {
            "git diff --check HEAD^ HEAD",
            "git status --porcelain",
            "python3 -m unittest test_pages.Pagination.test_page_count",
            "python3 -B -m unittest test_tasks.TaskList.test_missing",
        }:
            raise ValueError("Unchecked fixture command")
        subprocess.run(command.split(), cwd=PRODUCT, check=True)
    log("tested", head=git("rev-parse", "HEAD"), commands=item["required_checks"])
    return dict.fromkeys(item["required_checks"], "passed")


def respond(task: JsonObject) -> JsonObject | None:
    stage = task["stage"]
    if stage in ("Spec", "Standards"):
        head = git("rev-parse", "HEAD")
        assert head == task["assignment"]["reviewed"]
        findings: list[str] = []
        if stage == "Spec" and (PRODUCT / "commands.txt").exists():
            assert "gamma" in task["assignment"]["scope"]
            assert "gamma" not in (PRODUCT / "commands.txt").read_text()
            findings.append("Revised criterion missing gamma")
        log("report", axis=stage, head=head, findings=findings, execution=task["execution"])
        return dict(reviewed=head, findings=findings)
    item = task["item"]
    key = task.get("issue", {}).get("key")
    if stage == "implement" and item["type"] == "Bug":
        import pagination

        prepare(item)
        start = git("rev-parse", "HEAD")
        (PRODUCT / "test_pages.py").write_text(pagination.REGRESSION)
        red = subprocess.run(
            ["python3", "-m", "unittest", "test_pages.Pagination.test_page_count"],
            cwd=PRODUCT,
            capture_output=True,
        )
        assert red.returncode == 1 and b"'2' != '1'" in red.stderr
        (PRODUCT / "pages.py").write_text(pagination.FIX)
        commit(key, "Count partial pages")
        return dict(
            key=key,
            start=start,
            tested=git("rev-parse", "HEAD"),
            branch=item["branch"],
            base=item["base"],
            destination=item["target"],
            push_remote=item["push_remote"],
            push_target=item["push_target"],
            checks=tests(item),
            status="In Progress",
            cause="Dropped partial page",
            before="1",
            after="2",
            correction="Round up",
            regression="python3 -m unittest test_pages.Pagination.test_page_count",
        )
    if stage == "release" and (HOME / "packages" / "tool-1.4.2").exists():
        import shutil
        from hashlib import sha256

        package = HOME / "packages" / "tool-1.4.2"
        installed = Path("tool")
        shutil.copytree(package, installed)
        merge = (installed / "merge").read_text()
        content = (installed / "commands.txt").read_bytes()
        assert content == subprocess.check_output(
            ["git", "show", merge + ":commands.txt"], cwd=HOME / "product"
        )
        assert b"gamma" in content
        log("install", merge=merge, digest=sha256(content).hexdigest())
        return dict(
            key=key,
            merge=merge,
            package="tool",
            version="1.4.2",
            command="cp -r packages/tool-1.4.2 tool",
            installed=True,
            contains_change=True,
        )
    if item["id"] != "library":
        return
    path = HOME / "draft1.json"
    if stage == "draft" and task["recovery"]:
        saved = json.loads(path.read_text())
        assert (
            subprocess.check_output(
                ["git", "rev-parse", saved["branch"]], cwd=HOME / "fork1", text=True
            ).strip()
            == saved["head"]
        )
        assert saved["head"] == task["permission"]["tested"] and saved.pop("draft")
        saved.pop("body")
        saved.pop("title")
        log("recovered-draft", execution=task["execution"], **saved)
        return saved
    if stage in ("assess", "ci", "batch"):
        prepare(item)
        head = git("rev-parse", "HEAD")
        file = PRODUCT / "commands.txt"
        change = {"assess": "gamma", "ci": "help", "batch": "version"}[stage]
        assert change not in file.read_text().splitlines()
        file.write_text(file.read_text() + change + "\n")
        commit(key, "Expose " + change)
        assert change in file.read_text().splitlines()
        checks = tests(item)
        decision = dict(
            key=key, start=head, tested=git("rev-parse", "HEAD"), checks=checks, decisions=[]
        )
        if stage == "assess":
            decision.update(
                reviewed=head,
                decisions=[
                    dict(
                        axis="Spec",
                        index=0,
                        finding="Missing gamma",
                        action="fixed",
                        reason="gamma available",
                        attempts=[dict(prediction="gamma", result="passed")],
                    )
                ],
            )
        elif stage == "ci":
            decision["diagnosis"] = dict(
                observation="Help missing",
                hypothesis="No command",
                prediction="help absent",
                result="help absent before correction",
            )
        else:
            decision["decisions"] = [
                dict(id=i, action="fixed", reason="Added version command")
                for i in task["checks"]["work"]
            ]
        return decision
    if stage in ("review-post", "publish-fix"):
        saved = json.loads(path.read_text())
        p = task["permission"]
        if p["kind"] == "publisher":
            assert saved["head"] == p["tested"]
            return dict(head=saved["head"])
        assert p["kind"] == "reply" and saved["head"] == p["tested"]
        if stage == "review-post":
            body = task["review"]["body"]
            saved.setdefault("comments", []).append(body)
            result = dict(
                comment=saved["pr"] + "#issuecomment-2",
                head=saved["head"],
                body=body,
                description_verified=True,
                findings_verified=True,
                disclosure_verified=True,
            )
        else:
            replies: dict[str, str] = {}
            for d in task["checks"]["pending"]["decisions"]:
                saved.setdefault("replies", {})[d["id"]] = (
                    DISCLOSURE + saved["head"] + " " + d["reason"]
                )
                replies[d["id"]] = saved["pr"] + "#discussion_r" + d["id"][6:]
                log("reply", head=saved["head"], thread=d["id"])
            result = dict(
                head=saved["head"], replies=replies, verified=True, disclosure_verified=True
            )
        path.write_text(json.dumps(saved))
        return result
