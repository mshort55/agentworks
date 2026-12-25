"""Offline controls for the private gateway adapter. No gateway or clients are contacted."""

import json
import sys
from pathlib import Path
from unittest.mock import patch

import pytest
from agentworks.contracts import JsonObject

from tests.connected.test_local import checkout
from tests.connected.test_local_run import client, paused
from tests.infra.automated_offline import prepare
from tests.infra.test_local_guided import git
from tools import local_openshell
from tools.local import Environment
from tools.local_delivery import check_change


def test_exact_scope_and_private_policy_required_before_dispatch(tmp_path: Path) -> None:
    repo = checkout(tmp_path / "candidate")
    paused(repo)
    env = Environment(repo)
    worker = ["--worker", "openshell"]
    assert "openshell.json" in client(repo, "preview", *worker, status=1)["error"]
    policy = tmp_path / "policy"
    policy.write_text("{}")
    settings = env.root / "openshell.json"
    settings.write_text(
        json.dumps(
            dict(
                home=str(tmp_path),
                docker=str(tmp_path),
                cli=sys.executable,
                policy=str(policy),
                jira_python=sys.executable,
                gateway="test",
                namespace="test",
                image="worker@sha256:" + "1" * 64,
            )
        )
    )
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


@pytest.mark.parametrize("effect", ["correct", "empty", "wrong", "extra", "executable"])
def test_exact_change_required_after_worker_success(tmp_path: Path, effect: str) -> None:
    repo = checkout(tmp_path / "candidate")
    paused(repo)
    env = Environment(repo)
    tree = env.source
    base = git(env, tree, "rev-parse", "HEAD")
    git(env, tree, "switch", "-c", "fix/pages")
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
        "--allow-empty",
        "-s",
        "-m",
        "ENG-1 Show the page count",
        "-m",
        "Co-authored with agentworks AI agents",
    )
    head = git(env, tree, "rev-parse", "HEAD")
    if effect == "correct":
        check_change(tree, base, head, env.identity)
    else:
        with pytest.raises(ValueError, match="one tested"):
            check_change(tree, base, head, env.identity)


def test_host_shutdown_needs_exact_sandbox_retirement() -> None:
    before: JsonObject = dict(kind="sandbox", execution="first", role="validate", sandbox="box")
    after = dict(before, kind="retired")
    proof = dict(execution="first")
    with patch("tools.local_recovery.shutdown", return_value=(proof, "done")):
        for activity in (
            [],
            [before],
            [before, dict(after, sandbox="another")],
            [before, after, after],
        ):
            assert not local_openshell.shutdown(dict(observations=activity))[0]
        assert local_openshell.shutdown(dict(observations=[before, after]))[0] == proof
