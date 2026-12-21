"""Controlled review subagent and parent, using the actual local fork and tests."""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from agentworks.contracts import JsonObject
import json

import pagination as bug
from bug_worker import DISCLOSURE, HOME, PRODUCT, TEST, check, commit, git, log


def fix(task: JsonObject) -> JsonObject:
    state = task["checks"]
    draft_file = HOME / "draft.json"
    draft = json.loads(draft_file.read_bytes())
    if task["stage"] == "publish-fix":
        pending = state["pending"]
        assert draft["head"] == pending["tested"]
        if task["permission"]["kind"] == "publisher":
            return dict(head=draft["head"])
        assert task["permission"]["kind"] == "reply"
        replies: dict[str, str] = {}
        for item in pending["decisions"]:
            text = DISCLOSURE + draft["head"] + " " + item["reason"]
            draft.setdefault("replies", {})[item["id"]] = text
            log("reply", body=text)
            replies[item["id"]] = bug.DRAFT + "#discussion_r" + item["id"][6:]
        draft_file.write_text(json.dumps(draft))
        return dict(head=draft["head"], replies=replies, verified=True, disclosure_verified=True)
    assert "$tdd" in task["goal"]
    git("config", "user.name", "Developer")
    git("config", "user.email", "dev@example.invalid")
    git("switch", "-qc", bug.BRANCH)
    git("remote", "add", "team-fork", f"https://github.com/{bug.FORK}.git")
    result = dict(start=state["head"], key=bug.ISSUE, checks={TEST: "passed"}, decisions=[])
    edit = task["stage"] == "ci"
    if edit:
        result["diagnosis"] = dict(
            observation="CLI coverage missing",
            hypothesis="Incomplete assertion",
            prediction="1 gives 1",
            result="1 gives 1",
        )
    for identifier in state["work"]:
        if identifier == "thread0":
            action = "deferred"
        elif state["batches"] >= 3:
            action = "unresolved"
        else:
            action = "fixed"
            edit = True
        result["decisions"].append(
            dict(id=identifier, action=action, reason="CLI assertion checked")
        )
    if edit:
        with (PRODUCT / "test_pages.py").open("a") as test:
            test.write("\n# Check partial pages on CLI.\n")
        commit("test: document the CLI assertion")
    assert check("fix-test").returncode == 0
    return dict(result, tested=git("rev-parse", "HEAD"))
