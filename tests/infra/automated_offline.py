"""Explicit reduced Automated exercise. Linux, Codex, gh and a dedicated Jira adapter."""

import json
import os
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import pytest

from tests.connected.test_local import checkout, local
from tests.connected.test_local_progress import wait_for
from tests.connected.test_local_recovery import interrupt
from tests.connected.test_local_run import client
from tests.infra.test_local_guided import git, jira_writes, run
from tools.local import Environment
from tools.local_effects import Provider
from tools.local_run import Store


def prepare(env: Environment) -> str:
    [item] = json.loads((env.source / "tickets.json").read_text())
    tickets = [dict(item, id=name, pr=name) for name in ("api", "data")]
    tickets.append(
        dict(
            item,
            id="ui",
            type="Bug",
            key="ENG-1",
            verified=True,
            title="Show the page count",
            outcome="Add page.txt containing Page 1 of 2",
            pr="Display pagination",
            branch="fix/pages",
            depends_on=["merge:api", "merge:data"],
            required_checks=["check page.txt"],
        )
    )
    (env.source / "delivery.json").write_text(json.dumps(tickets))
    (env.source / "plan.md").write_text(
        "Simulate API and data merges. Fix ENG-1, link its draft and comment on the tested change.\n"
    )
    preview = client(env.worktree, "preview", "--tickets", "delivery.json")
    assert preview["tickets"] == tickets
    assert preview["files"]["plan.md"] == (env.source / "plan.md").read_text()
    return preview["digest"]


def test_review_scripted_scope(tmp_path: Path) -> None:
    env = Environment(checkout(tmp_path / "candidate"))
    local(env.worktree, "start")
    prepare(env)


def progress(
    env: Environment, digest: str, *, error: str = "", python: str | None = None
) -> dict[str, Any]:
    result = subprocess.run(
        [
            sys.executable,
            "-ISB",
            env.worktree / "bin/agentworks",
            "local",
            "progress",
            "--scripted",
            digest,
            "--jira-python",
            python or os.environ["AGENTWORKS_JIRA_PYTHON"],
            "--json",
        ],
        cwd=env.worktree,
        env=env.env | {"PATH": os.environ["PATH"]},
        timeout=90,
        capture_output=True,
        text=True,
    )
    assert result.returncode == int(bool(error)), (result.stdout, result.stderr)
    report = json.loads(result.stdout)
    if error:
        assert error in report["error"]
    return report


def submitted(repo: Path) -> tuple[Environment, str]:
    env = Environment(checkout(repo))
    cold = time.monotonic()
    state = local(repo, "start")
    warm = time.monotonic()
    assert state["ready"] and state["mode"] == "reduced"
    assert local(repo, "start") == state
    print(
        json.dumps(
            dict(
                reduced_cold_s=warm - cold,
                reduced_warm_s=time.monotonic() - warm,
                snapshot=state["snapshot"],
            )
        )
    )
    local(repo, "pause")
    digest = prepare(env)
    drop_args = ["submit", "--tickets", "delivery.json", "--approve", digest, "--disconnect"]
    result = subprocess.run(
        [sys.executable, "-ISB", repo / "bin/agentworks", "local", *drop_args],
        env={},
        capture_output=True,
        timeout=5,
    )
    assert result.returncode and b"Disconnected after saving" in result.stderr
    saved = client(repo, "inspect", digest)
    assert client(repo, "submit", "--tickets", "delivery.json")["link"] == saved["link"]
    assert saved == client(repo, "inspect", saved["link"]) == client(repo, "inspect", digest)
    assert "paused" in saved["blocker"] and not saved["observations"]
    return env, digest


class Neighbor:
    """An independent submission remains unchanged even after removing the active run."""

    def __init__(self, active: Environment, path: Path) -> None:
        self.env, self.digest = submitted(path)
        self.receipt = client(path, "inspect", self.digest)
        self.refs = git(self.env, self.env.remote, "show-ref")
        assert active.identity != self.env.identity

    def verify_and_remove(self) -> None:
        assert client(self.env.worktree, "inspect", self.digest) == self.receipt
        assert git(self.env, self.env.remote, "show-ref") == self.refs
        assert not jira_writes(self.env) and not run(self.env, "github", "history")
        local(self.env.worktree, "remove")


def test_missing_adapter_and_changed_approval_stop_before_clients(tmp_path: Path) -> None:
    env, digest = submitted(tmp_path / "candidate")
    progress(env, digest, error="adapter", python="/absent")
    (env.source / "delivery.json").write_text("[]")
    progress(env, digest, error="Approved inputs changed")
    assert not client(env.worktree, "inspect", digest)["observations"]
    assert not run(env, "github", "history")
    assert not jira_writes(env)


def test_inspect_reports_scripted_ui_failure_after_private_issue_disappears(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env, digest = submitted(tmp_path / "candidate")
    repo = env.worktree
    local(repo, "progress")
    for ticket in ("api", "data"):
        client(repo, "merge", digest, ticket)
    provider = Provider(env, digest)
    [issue] = provider.inspect()["issues"]
    provider.remove()

    # Scripted preflight needs an executable. Dispatch must stop before invoking it.
    codex = tmp_path / "codex"
    codex.write_text('#!/bin/sh\ntouch "$0.called"\nexit 1\n')
    codex.chmod(0o700)
    monkeypatch.setenv("PATH", str(tmp_path) + os.pathsep + os.defpath)
    report = progress(env, digest, python=sys.executable)
    view = client(repo, "inspect", digest)
    ui = view["receipt"]["issues"]["ui"]
    assert ui["released"] and ui["status"] == "failed"
    assert not any(e["kind"] == "dispatch" and e["ticket"] == "ui" for e in view["progress"])
    assert not (tmp_path / "codex.called").exists()
    assert not report["observed_clients"]
    assert provider.inspect() == dict(attempts=[issue["execution"]], issues=[])
    assert view["blocker"] == "ui failed. Private run issue changed before use"
    assert view["next_action"] == "Inspect worker and provider history before any further action."


@pytest.mark.parametrize("interrupted", [False, True])
def test_scripted_delivery(tmp_path: Path, interrupted: bool) -> None:
    began = time.monotonic()
    env, digest = submitted(tmp_path / "candidate")
    repo = env.worktree
    neighbor = Neighbor(env, tmp_path / "neighbor")
    assert run(env, "jira", "create", "Show the page count")["key"] == "ENG-1"
    original = client(repo, "inspect", digest)
    if interrupted:
        first = interrupt(env, digest)
        stopped = client(repo, "inspect", digest)
        assert stopped["receipt"]["execution"] == first and "progress" in stopped["next_action"]
    local(repo, "progress")
    client(repo, "merge", digest, "api")
    local(repo, "progress")
    before = client(repo, "inspect", digest)
    assert "data" in before["blocker"]
    assert not any(e.get("ticket") == "ui" and e["kind"] == "start" for e in before["observations"])
    merge = client(repo, "merge", digest, "data")
    try:
        local(repo, "resume")
        wait_for(repo, digest, "release", "ui")
        local(repo, "pause")
    finally:
        local(repo, "stop")
    local(repo, "start")
    eligible = client(repo, "inspect", digest)
    assert "--scripted" in eligible["next_action"]
    assert not any(e.get("ticket") == "ui" and e["kind"] == "claim" for e in eligible["attempts"])
    start = time.monotonic()
    report = progress(env, digest)
    saved = client(repo, "inspect", digest)
    assert saved["request"] == original["request"] and saved["link"] == original["link"]
    assert report["mode"] == "reduced" and report["full_local"] == "blocked"
    assert "OpenShell" in report["unavailable"] and "Docker" in report["unavailable"]
    assert "hosted" in report["unverified"]
    assert set(report["observed_clients"]) == {"gh", "jira", "codex"}
    print(json.dumps(dict(report=report, elapsed_to_draft_inspection_s=time.monotonic() - start)))
    progress(env, digest)
    assert client(repo, "inspect", saved["link"]) == saved
    verify_delivery(env, digest, saved, merge, tmp_path, interrupted)
    local(repo, "remove")
    assert not env.root.exists()
    neighbor.verify_and_remove()
    print(
        json.dumps(
            dict(
                total_s=time.monotonic() - began,
                external_wait_s=0,
                inference_s=0,
                interrupted=interrupted,
            )
        )
    )


def verify_delivery(
    env: Environment,
    digest: str,
    saved: dict[str, Any],
    merge: dict[str, Any],
    tmp_path: Path,
    interrupted: bool,
) -> None:
    ui = saved["receipt"]["issues"]["ui"]
    change = ui["implementation"]
    assert change["start"] == merge["merge"]
    assert change["tested"] == git(env, env.source, "rev-parse", "fix/pages")
    assert git(env, env.source, "show", "fix/pages:page.txt") == "Page 1 of 2"
    assert run(env, "jira", "inspect")["issues"]["ENG-1"]["status"]["name"] == "In Progress"
    assert ui["verification"]["tested"] == change["tested"]
    draft = ui["draft"]
    assert draft["tested"] == change["tested"]
    published = tmp_path / "published"
    git(env, env.source, "clone", "--no-local", "-b", "fix/pages", str(env.remote), str(published))
    assert git(env, published, "rev-parse", "HEAD") == change["tested"]
    assert git(env, published, "rev-parse", "HEAD^") == merge["merge"]
    assert git(env, published, "diff", "--name-only", "HEAD^", "HEAD") == "page.txt"
    assert (published / "page.txt").read_bytes() == b"Page 1 of 2\n"
    assert run(env, "jira", "inspect")["issues"]["ENG-1"]["customfield_10875"] == draft["pr"]
    history = run(env, "github", "history")
    assert [(w["method"], w["actor"], w["outcome"]) for w in history] == [
        ("push", "author", "accepted"),
        ("POST", "author", "accepted"),
        ("POST", "reviewer", "accepted"),
    ]
    assert history[0]["sha"] == change["tested"] and history[0]["branch"] == "fix/pages"
    assert history[1]["pull"]["draft"] and history[1]["pull"]["merged_at"] is None
    assert history[2]["review"]["commit_id"] == change["tested"]
    assert history[2]["review"]["state"] == "COMMENTED"
    assert "final review" in saved["next_action"]
    assert "merge" in saved["next_action"] and "issue closure" in saved["next_action"]
    assert [(w["actor"], w["method"], w["status"]) for w in jira_writes(env)] == [
        ("developer", "POST", 201),
        ("developer", "POST", 204),
        ("developer", "PUT", 204),
    ]
    starts = [e for e in saved["observations"] if e["kind"] == "start"]
    validations = [e["execution"] for e in starts if e["ticket"] == ""]
    assert len(validations) == 1 + int(interrupted)
    assert Provider(env, digest).inspect()["attempts"] == [validations[0]]
    assert [e["stage"] for e in starts if e["ticket"] == "ui"] == [
        "implement",
        "verify",
        "draft",
        "review",
    ]
    assert [e["ticket"] for e in starts if e["ticket"] in ("api", "data")] == ["api", "data"]
    assert len({e["execution"] for e in starts}) == len(starts)
    for kind in ("claim", "dispatch"):
        for collection in ("attempts", "progress"):
            assert [e["execution"] for e in saved[collection] if e["kind"] == kind] == [
                e["execution"] for e in starts
            ]
    [codex] = [e for e in saved["observations"] if e["kind"] == "codex"]
    assert codex["client"].startswith("codex-cli") and codex["interfaces"] == ["lo"]
    assert codex["termination"] == "verified" and codex["adapter"]["jira-mcp-server"]


def test_revoked_after_release_cannot_start_clients(tmp_path: Path) -> None:
    env, digest = submitted(tmp_path / "candidate")
    local(env.worktree, "progress")
    for ticket in ("api", "data"):
        client(env.worktree, "merge", digest, ticket)
    local(env.worktree, "progress")
    Store(env.database).observe(digest, dict(kind="revoked"))
    progress(env, digest, error="Approval revoked")
    saved = client(env.worktree, "inspect", digest)
    assert not any(e["kind"] == "start" and e["ticket"] == "ui" for e in saved["observations"])
    assert not run(env, "github", "history") and not jira_writes(env)


def test_lost_draft_reply_requires_inspection_without_replay(tmp_path: Path) -> None:
    lost_reply(tmp_path, "draft")


def test_lost_link_reply_requires_inspection_without_replay(tmp_path: Path) -> None:
    lost_reply(tmp_path, "link")


def lost_reply(tmp_path: Path, operation: str) -> None:
    env, digest = submitted(tmp_path / "candidate")
    repo = env.worktree
    assert run(env, "jira", "create", "Show the page count")["key"] == "ENG-1"
    local(repo, "progress")
    for ticket in ("api", "data"):
        client(repo, "merge", digest, ticket)
    fault = env.root / f"drop-{operation}-reply"
    fault.touch()
    try:
        failure = progress(env, digest, error="without a result")
    finally:
        fault.unlink()

    saved = client(repo, "inspect", digest)
    ui = saved["receipt"]["issues"]["ui"]
    assert ui["stage"] == "draft" and "draft" not in ui
    starts = [e for e in saved["observations"] if e["kind"] == "start" and e["ticket"] == "ui"]
    assert [e["stage"] for e in starts] == ["implement", "verify", "draft"]
    assert starts[-1]["execution"] == ui["execution"]
    push, draft = run(env, "github", "history")
    assert (push["method"], push["outcome"], push["branch"]) == ("push", "accepted", "fix/pages")
    assert (draft["method"], draft["outcome"]) == ("POST", "accepted")
    assert draft["dropped"] is (operation == "draft")
    assert draft["pull"]["draft"]
    tested = ui["verification"]["tested"]
    assert draft["pull"]["head"]["sha"] == push["sha"] == tested
    assert git(env, env.remote, "rev-parse", "refs/heads/fix/pages") == tested
    writes = jira_writes(env)
    jira = run(env, "jira", "inspect")
    links = [a for a in jira["gate"] if a["operation"] == "link"]
    expected = [("POST", 201), ("POST", 204)]
    if operation == "link":
        url = draft["pull"]["html_url"]
        expected.append(("PUT", 204))
        assert writes[-1]["fault"] == "drop"
        assert writes[-1]["body"]["fields"]["customfield_10875"] == url
        assert jira["issues"]["ENG-1"]["customfield_10875"] == url
        assert links == [dict(operation="link", target="ENG-1", value=url, verdict="allowed")]
    else:
        assert not links
    assert [(w["method"], w["status"]) for w in writes] == expected

    local(repo, "progress")
    progress(env, digest)
    # An independent queued run makes the automatic pass observable.
    other = client(repo, "preview")["digest"]
    client(repo, "submit", "--approve", other)
    try:
        local(repo, "resume")
        wait_for(repo, other, "accepted", "change")
    finally:
        local(repo, "stop")
    assert client(repo, "inspect", saved["link"]) == saved
    assert git(env, env.remote, "rev-parse", "refs/heads/fix/pages") == tested
    assert run(env, "github", "history") == [push, draft]
    assert jira_writes(env) == writes
    assert run(env, "jira", "inspect") == jira
    assert "draft" in saved["blocker"]
    assert "draft" in failure["error"]
    for advice in (failure["error"], saved["next_action"]):
        assert "Inspect" in advice and "GitHub" in advice and "Jira" in advice
        assert "progress" not in advice and "Retry" not in advice
