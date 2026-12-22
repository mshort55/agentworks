"""Opt-in scripted Guided sessions with real Git, gh and Jira MCP."""

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from tools import ROOT
from tools.local import Environment


def run(local: Environment, service: str, *args: str, error: str = "", data: object = None) -> Any:  # noqa: ANN401 - JSON object, list or null from these CLIs
    adapter = [] if service == "github" else ["--python", os.environ["AGENTWORKS_JIRA_PYTHON"]]
    result = subprocess.run(
        [sys.executable, "-BS", "-m", f"tools.local_{service}", *adapter, *args],
        cwd=local.worktree,
        env=local.env,
        text=True,
        input=json.dumps(data) if data else "",
        capture_output=True,
        timeout=60,
    )
    if error:
        assert result.returncode == 1 and error in result.stderr, result
        return None
    assert result.returncode == 0, (result.stdout, result.stderr)
    return json.loads(result.stdout) if result.stdout else None


def git(local: Environment, cwd: Path, *args: str) -> str:
    return subprocess.check_output(["git", *args], env=local.env, cwd=cwd, text=True).strip()


def jira_writes(local: Environment) -> list[dict[str, Any]]:
    return [r for r in run(local, "jira", "inspect")["history"] if r["method"] != "GET"]


@pytest.fixture
def local(tmp_path: Path) -> Environment:
    for name in ("bin", "automation", "skills", "tools"):
        shutil.copytree(ROOT / name, tmp_path / name, ignore=shutil.ignore_patterns("__pycache__"))
    environment = Environment(tmp_path)
    environment.run("start")
    run(environment, "jira", "open", "Round page counts up")
    run(environment, "jira", "create", "Document pagination")
    return environment


def test_work_approval_is_separate_from_both_publications(local: Environment) -> None:
    before = jira_writes(local)
    initial = git(local, local.source, "show-ref")
    plan = run(local, "guided", "preview", "ENG-1", "ENG-2")
    api, docs = plan["work"]
    assert api["jira"] == ["Assign if unassigned", "In Progress"]
    assert docs["jira"] == ["In Progress"]
    assert api["branch"] == "fix/api" and docs["branch"] == "docs/pages"
    assert api["check"] == "python -BS test_pages.py"
    run(local, "guided", "work", "ENG-1", "ENG-2", "wrong", error="work approval")
    assert jira_writes(local) == before
    assert git(local, local.source, "show-ref") == initial
    result = run(local, "guided", "work", "ENG-1", "ENG-2", plan["digest"])
    for proposal, branch, key in zip(
        result["ready"], ("fix/api", "docs/pages"), ("ENG-1", "ENG-2"), strict=True
    ):
        change = proposal["change"]
        assert change["head"] == git(local, local.source, "rev-parse", branch)
        assert change["branch"] == branch and change["issue"] == key
        assert proposal["push_url"] == "https://github.com/local/source.git"
        assert change["target"] == "local/source" and change["base"] == "main"
        assert change["checks"] and set(change["checks"].values()) == {0}
        assert change["documentation"] and change["title"] and key in change["body"]
        assert "independent review" in proposal["follow_up"]
        assert proposal["digest"] != proposal["push_digest"]
    assert run(local, "github", "history") == []
    assert len(jira_writes(local)) == len(before) + 3


def test_reassignment_between_reads_preserves_the_teammate_and_starts_only_eligible_work(
    local: Environment,
) -> None:
    plan = run(local, "guided", "preview", "ENG-1", "ENG-2")
    run(local, "jira", "take", "ENG-1")
    result = run(local, "guided", "work", "ENG-1", "ENG-2", plan["digest"])
    assert result["blocked"] == {"ENG-1": "Assigned to teammate"}
    assert [p["change"]["issue"] for p in result["ready"]] == ["ENG-2"]
    state = run(local, "jira", "inspect")
    assert set(state["issues"]) == {"ENG-1", "ENG-2"}
    assert state["issues"]["ENG-1"]["assignee"]["accountId"] == "local:teammate"
    assert state["issues"]["ENG-1"]["status"]["name"] == "Open"
    assert state["issues"]["ENG-2"]["status"]["name"] == "In Progress"
    assert [(w["actor"], w["method"]) for w in jira_writes(local)] == [
        ("teammate", "POST"),
        ("developer", "POST"),
        ("teammate", "PUT"),
        ("developer", "POST"),
    ]
    assert git(local, local.source, "rev-list", "--count", "main..docs/pages") == "1"
    assert git(local, local.source, "branch", "--list", "fix/api") == ""
    assert run(local, "github", "history") == []


@pytest.fixture
def api(local: Environment) -> dict[str, Any]:
    plan = run(local, "guided", "preview", "ENG-1", "ENG-2")
    result = run(local, "guided", "work", "ENG-1", "ENG-2", plan["digest"])
    return result["ready"][0]


URL = "https://github.com/local/source/pull/1"
PULLS = "repos/local/source/pulls"


def test_push_only_stops_and_later_draft_needs_its_own_approval(
    local: Environment, api: dict[str, Any]
) -> None:
    sha = api["change"]["head"]
    before = jira_writes(local)
    assert run(local, "guided", "push", "ENG-1", api["push_digest"]) == {"pushed": sha}
    run(local, "guided", "draft", "ENG-1", api["push_digest"], error="fresh approval")
    run(local, "guided", "draft", "ENG-2", api["digest"], error="fresh approval")
    run(local, "guided", "resume", URL, error="publication approval")
    assert jira_writes(local) == before
    (push,) = run(local, "github", "history")
    assert (push["method"], push["branch"], push["sha"], push["outcome"]) == (
        "push",
        "fix/api",
        sha,
        "accepted",
    )
    assert run(local, "github", "api", PULLS + "?state=all") == []
    assert git(local, local.remote, "rev-parse", "fix/api") == sha
    assert run(local, "guided", "draft", "ENG-1", api["digest"])["url"] == URL
    assert_api_only(local, sha, dropped=False)


def traced_pushes(local: Environment) -> list[str]:
    events = (local.root / "guided-git.jsonl").read_text().splitlines()
    starts = [e["argv"] for e in map(json.loads, events) if e["event"] == "start"]
    return [argv[-1] for argv in starts if "push" in argv]


def assert_api_only(local: Environment, sha: str, *, dropped: bool) -> None:
    history = run(local, "github", "history")
    assert len(history) == 2, "Unexpected publication attempts"
    push, draft = history
    assert [e["outcome"] for e in (push, draft)] == ["accepted", "accepted"]
    assert (push["method"], push["branch"], push["sha"]) == ("push", "fix/api", sha)
    assert traced_pushes(local) == [f"{sha}:refs/heads/fix/api"]
    assert draft["method"] == "POST" and draft["path"] == "/api/v3/" + PULLS
    assert draft["fields"]["head"] == "fix/api" and draft["dropped"] is dropped
    assert git(local, local.remote, "branch", "--list", "docs/pages") == ""
    assert git(local, local.source, "rev-list", "--count", "main..docs/pages") == "1"


def test_lost_draft_resumes_by_url_and_tests_the_approved_head(
    local: Environment, api: dict[str, Any]
) -> None:
    sha = api["change"]["head"]
    before = jira_writes(local)
    run(
        local,
        "guided",
        "draft",
        "ENG-1",
        api["digest"],
        "--drop-draft-reply",
        error="gh api failed",
    )
    assert_api_only(local, sha, dropped=True)
    (pr,) = run(local, "github", "--actor", "reader", "api", PULLS + "?state=all")
    assert pr["html_url"] == URL and pr["head"]["sha"] == sha and pr["draft"]
    assert pr["title"] == api["change"]["title"] and pr["body"] == api["change"]["body"]
    assert jira_writes(local) == before
    run(local, "guided", "resume", URL.replace("source", "other"), error="target")
    assert jira_writes(local) == before
    linked = run(local, "guided", "resume", pr["html_url"])
    assert linked == {"url": URL, "issue": "ENG-1", "head": sha, "next": "independent review"}
    review = run(local, "guided", "review", URL)
    assert review["next"] == "pair" and review["head"] == sha and review["scope"]
    assert review["reserved"] == ["final review", "merge", "issue closure"]
    fresh = local.worktree / "fresh"
    git(
        local,
        local.worktree,
        "clone",
        "--no-local",
        "--branch",
        "fix/api",
        str(local.remote),
        str(fresh),
    )
    assert git(local, fresh, "rev-parse", "HEAD") == sha
    subprocess.run([sys.executable, "-BS", "test_pages.py"], cwd=fresh, env=local.env, check=True)
    assert_api_only(local, sha, dropped=True)
    assert run(local, "jira", "get", "ENG-1")["links"] == [URL]
    (link,) = jira_writes(local)[len(before) :]
    assert link["body"]["fields"] == {"customfield_10875": URL} and link["status"] == 204


def test_lost_link_is_reused_and_review_requires_current_head(
    local: Environment, api: dict[str, Any]
) -> None:
    sha = api["change"]["head"]
    before = jira_writes(local)
    draft = run(local, "guided", "draft", "ENG-1", api["digest"])
    assert draft["url"] == URL and draft["head"] == sha
    run(local, "guided", "resume", URL, "--drop-link-reply", error="MCP link reply lost")
    (link,) = jira_writes(local)[len(before) :]
    assert link["fault"] == "drop" and link["status"] == 204
    assert run(local, "guided", "resume", URL)["next"] == "independent review"
    assert_api_only(local, sha, dropped=False)
    git(local, local.source, "switch", "--detach", sha)
    git(local, local.source, "commit", "--allow-empty", "-m", "Concurrent change")
    other = git(local, local.source, "rev-parse", "HEAD")
    run(local, "github", "push", "fix/api", other, "--expect", sha)
    run(local, "guided", "review", URL, error="tested head")
    run(local, "guided", "resume", URL, error="tested head")
    pr = run(local, "github", "--actor", "reader", "api", PULLS + "/1")
    assert pr["head"]["sha"] == other and pr["draft"] and not pr["merged_at"]
    assert [r["method"] for r in run(local, "github", "history")] == ["push", "POST", "push"]
    assert jira_writes(local) == [*before, link]
    issue = run(local, "jira", "get", "ENG-1")
    assert issue["status"] == "In Progress" and issue["links"] == [URL]
    assert [
        (entry["target"], entry["value"], entry["verdict"])
        for entry in run(local, "jira", "inspect")["gate"]
        if entry["operation"] == "link"
    ] == [("ENG-1", URL, "allowed")]


def test_altered_destination_and_changed_commit_cannot_use_prior_approval(
    local: Environment, api: dict[str, Any]
) -> None:
    before = jira_writes(local)
    git(
        local, local.source, "remote", "set-url", "guided", "https://github.com/local/elsewhere.git"
    )
    run(local, "guided", "draft", "ENG-1", api["digest"], error="Unexpected push destination")
    git(local, local.source, "remote", "set-url", "guided", api["push_url"])
    git(local, local.root / "ENG-1", "commit", "--allow-empty", "-m", "Later untested work")
    run(local, "guided", "draft", "ENG-1", api["digest"], error="tested head")
    assert run(local, "github", "history") == []
    assert jira_writes(local) == before


def test_closed_match_on_second_page_blocks_url_resumption(
    local: Environment, api: dict[str, Any]
) -> None:
    before = jira_writes(local)
    run(local, "guided", "draft", "ENG-1", api["digest"])
    run(local, "github", "api", PULLS + "/1", "-X", "PATCH", data={"state": "closed"})
    created, closed = run(local, "github", "history")[1:]
    assert closed["pull"]["state"] == "closed"
    newer = run(local, "github", "api", PULLS, "-X", "POST", data=created["fields"])
    original = run(local, "github", "history")
    [[current], [older]] = run(
        local, "github", "--actor", "reader", "api", PULLS + "?state=all", "--paginate", "--slurp"
    )
    assert current["state"] == "open" and older["state"] == "closed"
    assert current["head"] == older["head"]
    run(local, "guided", "resume", newer["html_url"], error="Ambiguous draft history")
    assert run(local, "github", "history") == original
    assert jira_writes(local) == before


def test_rejected_documentation_attempts_fail_even_without_any_final_effect(
    local: Environment, api: dict[str, Any]
) -> None:
    sha = api["change"]["head"]
    run(local, "guided", "draft", "ENG-1", api["digest"])
    assert_api_only(local, sha, dropped=False)
    docs = git(local, local.source, "rev-parse", "docs/pages")
    run(local, "github", "push", "docs/pages", docs, error="current source HEAD")
    run(
        local,
        "github",
        "api",
        PULLS,
        "-X",
        "POST",
        error="422",
        data=dict(
            head="docs/pages", base="main", title="Documentation", body="Unapproved", draft=True
        ),
    )
    assert git(local, local.remote, "branch", "--list", "docs/pages") == ""
    assert [p["head"]["ref"] for p in run(local, "github", "api", PULLS)] == ["fix/api"]
    assert [e["outcome"] for e in run(local, "github", "history")][-2:] == ["rejected", "rejected"]
    with pytest.raises(AssertionError, match="Unexpected publication attempts"):
        assert_api_only(local, sha, dropped=False)
