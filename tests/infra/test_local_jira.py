"""Opt in with AGENTWORKS_JIRA_PYTHON pointing to the dedicated adapter interpreter."""

import json
import os
import shlex
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from tools import ROOT
from tools.local import Environment, snapshot


def checkout(path: Path) -> Environment:
    snapshot(ROOT, path)
    local = Environment(path)
    local.run("start")
    return local


def jira(local: Environment, *args: str, fails: bool = False) -> dict[str, Any]:
    python = os.environ["AGENTWORKS_JIRA_PYTHON"]
    result = subprocess.run(
        [sys.executable, "-m", "tools.local_jira", "--python", python, *args],
        cwd=local.worktree,
        env=local.env,
        text=True,
        capture_output=True,
        timeout=30,
    )
    assert result.returncode == int(fails), (result.stdout, result.stderr)
    return json.loads(result.stdout)


def test_create_and_reopen_through_mcp(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # Check the environment passed to both the preflight and the actual server.
    python = shlex.quote(os.environ["AGENTWORKS_JIRA_PYTHON"])
    wrapper = tmp_path / "check-env"
    wrapper.write_text(
        f'#!/bin/sh\n[ "$FASTMCP_CHECK_FOR_UPDATES" = off ] || exit 2\nexec {python} "$@"\n'
    )
    wrapper.chmod(0o700)
    monkeypatch.setenv("AGENTWORKS_JIRA_PYTHON", str(wrapper))
    local = checkout(tmp_path / "checkout")
    created = jira(local, "create", "Fix regression")
    issue = jira(local, "get", created["key"])
    assert issue["summary"] == "Fix regression"
    assert issue["assignee"] == "developer"
    assert issue["activity"] == "Quality"
    assert issue["points"] == 5
    for package in ("jira-mcp-server", "jira", "mcp"):
        assert issue["client"][package]


def test_teammate_claims_between_reads(tmp_path: Path) -> None:
    local = checkout(tmp_path / "first")
    key = jira(local, "open", "Reused issue")["key"]
    assert jira(local, "get", key)["assignee"] is None
    jira(local, "take", key)
    assert jira(local, "assign", key, fails=True)["error"] == "Gate refused update_issue"
    assert jira(local, "get", key)["assignee"] == "teammate"
    state = jira(local, "inspect")
    assert state["issues"][key]["assignee"]["accountId"] == "local:teammate"
    attempts = [item for item in state["history"] if item["method"] != "GET"]
    assert [(a["method"], a["actor"], a["status"]) for a in attempts] == [
        ("POST", "teammate", 201),
        ("PUT", "teammate", 204),
    ]
    assert attempts[-1]["body"]["fields"]["assignee"] == {"accountId": "local:teammate"}


def test_unclaimed_issue_can_proceed_once(tmp_path: Path) -> None:
    local = checkout(tmp_path / "first")
    key = jira(local, "open", "Ready for delivery")["key"]
    assert jira(local, "assign", key)["assignee"] == "developer"
    jira(local, "transition", key, "In Progress")
    issue = jira(local, "get", key)
    assert issue["status"] == "In Progress"
    assert issue["assignee"] == "developer"
    attempts = [item for item in jira(local, "inspect")["history"] if item["method"] != "GET"]
    assert [(a["method"], a["actor"], a["status"]) for a in attempts] == [
        ("POST", "teammate", 201),
        ("PUT", "developer", 204),
        ("POST", "developer", 204),
    ]


def test_lost_link_reply_and_rejected_write(tmp_path: Path) -> None:
    local = checkout(tmp_path / "first")
    key = jira(local, "create", "Link issue")["key"]
    pr = "https://github.invalid/local/source/pull/8"
    second = "https://github.invalid/local/source/pull/9"
    lost = jira(local, "link", key, pr, "--fault", "drop", fails=True)
    assert lost["error"] == "MCP link reply lost"
    assert jira(local, "get", key)["links"] == [pr]
    assert jira(local, "link", key, pr, fails=True)["error"] == "Gate refused update_issue"
    after_retry = jira(local, "inspect")
    assert [entry for entry in after_retry["gate"] if entry["operation"] == "link"] == [
        dict(operation="link", target=key, value=pr, verdict="allowed"),
        dict(operation="link", target=key, value=pr, verdict="refused"),
    ]
    assert [entry["status"] for entry in after_retry["history"] if entry["method"] == "PUT"] == [
        204
    ]
    rejected = jira(local, "link", key, second, "--fault", "reject", fails=True)
    assert rejected["error"] == "Jira rejected link"
    assert jira(local, "get", key)["links"] == [pr]
    jira(local, "link", key, second)
    assert jira(local, "get", key)["links"] == [pr, second]
    state = jira(local, "inspect")
    assert state["issues"][key]["customfield_10875"] == f"{pr}, {second}"
    writes = [item for item in state["history"] if item["method"] == "PUT"]
    assert [(item["status"], item.get("fault")) for item in writes] == [
        (204, "drop"),
        (403, "reject"),
        (204, None),
    ]


def test_cleanup_is_scoped_to_one_environment(tmp_path: Path) -> None:
    first = checkout(tmp_path / "first")
    second = checkout(tmp_path / "second")
    jira(first, "create", "Discard")
    jira(second, "create", "Keep")
    before = jira(second, "inspect")
    first.run("stop")
    assert jira(first, "inspect")["issues"]["ENG-1"]["summary"] == "Discard"
    first.run("reset")
    assert jira(first, "inspect") == {"issues": {}, "history": [], "gate": []}
    first.run("remove")
    assert jira(first, "inspect", fails=True)["error"] == "Run agentworks local start first"
    assert jira(second, "inspect") == before
    assert jira(second, "get", "ENG-1")["summary"] == "Keep"


def test_assignment_preserves_an_existing_link(tmp_path: Path) -> None:
    local = checkout(tmp_path / "checkout")
    key = jira(local, "open", "Linked before assignment")["key"]
    pr = "https://github.invalid/local/source/pull/4"
    jira(local, "link", key, pr)
    assert jira(local, "assign", key)["links"] == [pr]
