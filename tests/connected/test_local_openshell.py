"""Offline controls for the private gateway adapter. No gateway or clients are contacted."""

import json
import sys
from pathlib import Path

import pytest
from agentworks.contracts import JsonObject

from tests.connected.test_local import checkout
from tests.connected.test_local_run import client, paused
from tests.infra.automated_offline import prepare
from tests.infra.test_local_guided import git
from tools import local_openshell
from tools.local import Environment
from tools.local_delivery import check_change


def configure_openshell(env: Environment, home: Path, policy: Path, cli: Path) -> None:
    settings = env.root / "openshell.json"
    settings.write_text(
        json.dumps(
            dict(
                home=str(home),
                docker=str(home),
                cli=str(cli),
                policy=str(policy),
                jira_python=sys.executable,
                gateway="test",
                namespace="test",
                image="worker@sha256:" + "1" * 64,
            )
        )
    )


def test_exact_scope_and_private_policy_required_before_dispatch(tmp_path: Path) -> None:
    repo = checkout(tmp_path / "candidate")
    paused(repo)
    env = Environment(repo)
    worker = ["--worker", "openshell"]
    assert "openshell.json" in client(repo, "preview", *worker, status=1)["error"]
    policy = tmp_path / "policy"
    policy.write_text("{}")
    configure_openshell(env, tmp_path, policy, Path(sys.executable))
    assert "exact scripted" in client(repo, "preview", *worker, status=1)["error"]
    reduced = prepare(env)
    selected = [*worker, "--tickets", "delivery.json"]
    preview = client(repo, "preview", *selected)
    digest = preview["digest"]
    assert preview["substitutions"] and digest != reduced
    client(repo, "submit", *selected, "--approve", digest)
    policy.write_text('{"new": true}')
    assert "worker inputs changed" in client(repo, "progress", status=1)["error"]
    view = client(repo, "inspect", digest)
    assert [e["kind"] for e in view["attempts"]] == ["runs", "requests"]
    assert not any(e["kind"] == "start" for e in view["observations"])


def commit_page(env: Environment, effect: str = "correct") -> str:
    tree = env.source
    page = tree / "page.txt"
    if effect != "empty":
        page.write_bytes(b"Page 1 of 2\n" + (b" " if effect == "wrong" else b""))
        git(env, tree, "add", "page.txt")
    if effect == "extra":
        git(env, tree, "add", "tickets.json")
    if effect == "executable":
        git(env, tree, "update-index", "--chmod=+x", "page.txt")
    git(
        env,
        tree,
        "commit",
        *(["--allow-empty"] if effect == "empty" else []),
        "-s",
        "-m",
        "ENG-1 Show the page count",
        "-m",
        "Co-authored with agentworks AI agents",
    )
    return git(env, tree, "rev-parse", "HEAD")


@pytest.mark.parametrize("effect", ["correct", "empty", "wrong", "extra", "executable"])
def test_exact_change_required_after_worker_success(tmp_path: Path, effect: str) -> None:
    repo = checkout(tmp_path / "candidate")
    paused(repo)
    env = Environment(repo)
    tree = env.source
    base = git(env, tree, "rev-parse", "HEAD")
    git(env, tree, "switch", "-c", "fix/pages")
    head = commit_page(env, effect)
    if effect == "correct":
        check_change(tree, base, head, env.identity)
    else:
        with pytest.raises(ValueError, match="one tested"):
            check_change(tree, base, head, env.identity)


def test_host_shutdown_needs_exact_sandbox_retirement() -> None:
    before: JsonObject = dict(kind="sandbox", execution="first", role="validate", sandbox="box")
    after = dict(before, kind="retired")
    receipt = dict(
        run="run", revision="run", execution="first", attempt="first", dispatched="first"
    )
    process = dict(
        run="run",
        revision="run",
        execution="first",
        stage="validate",
        ticket="",
        pid=42,
        observer="host",
    )
    start = dict(process, kind="start")
    exited = dict(process, kind="exit")
    progress = [
        dict(execution="first", ticket="", kind="claim"),
        dict(execution="first", ticket="", kind="dispatch"),
        dict(process, kind="shutdown"),
    ]
    view = dict(receipt=receipt, progress=progress)
    for activity in (
        [],
        [before],
        [before, dict(after, sandbox="another")],
        [before, after, after],
    ):
        assert not local_openshell.shutdown(dict(view, observations=[start, *activity, exited]))[0]
    complete = dict(view, observations=[start, before, after, exited])
    assert local_openshell.shutdown(complete)[0] == dict(process, attempt="first")


@pytest.mark.parametrize(
    "fault",
    [
        "no-directory",
        "missing-log",
        "orphan",
        "invalid-owner",
        "redirect",
        "broken",
        "unfinished",
        "different-id",
        "mismatch",
    ],
)
def test_uncertain_sandbox_retains_reconciliation_records(tmp_path: Path, fault: str) -> None:
    env = Environment(checkout(tmp_path / "candidate"))
    paused(env.worktree)
    sandbox = "22a8880f-c503-4373-819b-e0350e077755"
    other = "6d7043f2-2958-45fa-b36f-30b4bc39f195"
    box = env.root / "sandboxes" / "aw-0123456789abcdef"
    box.mkdir(parents=True)
    owner = box / "owner"
    owner.write_text("a" * 32)
    log = box / "events.jsonl"

    def record(kind: str, identity: str = sandbox) -> str:
        return json.dumps(dict(id=identity, event=kind, time=1.0)) + "\n"

    correct = record("created") + record("deleting") + record("absent")
    log.write_text(correct)
    if fault == "missing-log":
        log.unlink()
    elif fault == "orphan":
        owner.unlink()
    elif fault == "invalid-owner":
        owner.write_text("")
    elif fault == "redirect":
        log.replace(tmp_path / "log")
        log.symlink_to(tmp_path / "log")
    elif fault == "broken":
        log.write_text("invalid\n" + correct)
    elif fault == "unfinished":
        log.write_text(record("created") + record("deleting"))
    elif fault == "different-id":
        log.write_text(record("created") + record("deleting") + record("absent", other))
    elif fault in ("no-directory", "mismatch"):
        from tools.local_run import Store

        Store(env.database).observe("example", dict(kind="sandbox", name=box.name, sandbox=other))
        if fault == "no-directory":
            box.rename(tmp_path / "moved")
    for operation in ("stop", "reset", "remove"):
        with pytest.raises(ValueError, match="sandbox retirement"):
            env.run(operation)
        assert env.root.is_dir() and env.source.is_dir()
        assert box.exists() == (fault != "no-directory")
    if fault == "unfinished":
        log.write_text(correct)
        assert env.run("stop")["termination"] == "verified"
        assert env.run("reset")["ready"]
        assert env.run("remove")["removed"]
