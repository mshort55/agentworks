"""Opt-in contract with real gh in a loopback-only network namespace."""

import json
import shutil
import subprocess
import sys
from pathlib import Path

from tools import ROOT
from tools.local import Environment


def checkout(path: Path) -> Environment:
    for name in ("bin", "automation", "skills", "tools"):
        shutil.copytree(ROOT / name, path / name, ignore=shutil.ignore_patterns("__pycache__"))
    local = Environment(path)
    local.run("start")
    return local


def github(local: Environment, *args: str, data: object = None) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-BS", "-m", "tools.local_github", *args],
        env=local.env,
        cwd=local.worktree,
        capture_output=True,
        input=json.dumps(data) if data is not None else "",
        text=True,
        timeout=15,
    )


def test_reader_sees_bare_remote_refs(tmp_path: Path) -> None:
    local = checkout(tmp_path)
    result = github(local, "--actor", "reader", "api", "user")
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout)["login"] == "reader"
    result = github(local, "api", "repos/local/source/git/matching-refs/heads/main")
    assert result.returncode == 0, result.stderr
    sha = subprocess.check_output(
        ["git", "rev-parse", "main"], env=local.env, cwd=local.remote, text=True
    ).strip()
    assert json.loads(result.stdout) == [{"ref": "refs/heads/main", "object": {"sha": sha}}]


PULLS = "repos/local/source/pulls"
DRAFT = dict(
    title="Pages",
    body="Test",
    base="main",
    head="local:fix/pages",
    draft=True,
    maintainer_can_modify=False,
)


def publish(local: Environment) -> str:
    for command in [
        ["commit", "--allow-empty", "-m", "Fix pages"],
        ["push", "origin", "HEAD:refs/heads/fix/pages"],
    ]:
        subprocess.run(
            ["git", *command], cwd=local.source, env=local.env, check=True, capture_output=True
        )
    return subprocess.check_output(
        ["git", "rev-parse", "HEAD"], cwd=local.source, env=local.env, text=True
    ).strip()


def test_saved_draft_survives_disconnect(tmp_path: Path) -> None:
    local = checkout(tmp_path)
    sha = publish(local)
    absent = github(local, "reconcile", "fix/pages", sha)
    assert absent.returncode == 0, absent.stderr
    lost = github(local, "api", PULLS, "-X", "POST", "--drop-draft-reply", data=DRAFT)
    assert lost.returncode == 1 and "EOF" in lost.stderr, lost.stderr
    (attempt,) = json.loads(github(local, "history").stdout)
    assert attempt["method"] == "POST" and attempt["outcome"] == "accepted"
    assert attempt["dropped"] and attempt["actor"] == "author"
    saved = github(local, "--actor", "reader", "api", PULLS + "/1")
    assert saved.returncode == 0, saved.stderr
    pr = json.loads(saved.stdout)
    assert pr["html_url"] == "https://github.com/local/source/pull/1"
    assert pr["head"]["sha"] == sha and pr["draft"] is True
    assert pr["user"]["login"] == "author"
    recovered = github(local, "reconcile", "fix/pages", sha)
    assert recovered.returncode == 0, recovered.stderr
    assert absent.stdout != recovered.stdout
    assert json.loads(absent.stdout) == {"head": sha, "draft": None}
    assert json.loads(recovered.stdout) == {"head": sha, "draft": pr["html_url"]}
    assert json.loads(github(local, "history").stdout) == [attempt]


def test_closed_draft_and_rejected_duplicate_remain_in_history(tmp_path: Path) -> None:
    local = checkout(tmp_path)
    publish(local)
    create = ("api", PULLS, "-X", "POST")
    first = github(local, *create, data=DRAFT)
    assert first.returncode == 0, first.stderr
    second = github(local, *create, data=DRAFT)
    assert second.returncode == 1 and "422" in second.stderr
    close = github(local, "api", PULLS + "/1", "-X", "PATCH", data={"state": "closed"})
    assert close.returncode == 0, close.stderr
    assert (
        json.loads(github(local, "--actor", "reader", "api", PULLS + "/1").stdout)["state"]
        == "closed"
    )
    original, rejected, closed = json.loads(github(local, "history").stdout)
    assert original["pull"]["state"] == "open"
    assert rejected["outcome"] == "rejected" and rejected["fields"] == DRAFT
    assert closed["pull"]["state"] == "closed"


def test_reader_sees_review_of_published_head_after_restart(tmp_path: Path) -> None:
    local = checkout(tmp_path)
    sha = publish(local)
    assert github(local, "api", PULLS, "-X", "POST", data=DRAFT).returncode == 0
    endpoint = PULLS + "/1/reviews"
    review = {"event": "COMMENT", "body": "Confirmed", "commit_id": sha}
    result = github(local, "--actor", "reviewer", "api", endpoint, "-X", "POST", data=review)
    assert result.returncode == 0, result.stderr
    local.run("stop")
    stopped = github(local, "history")
    assert stopped.returncode == 0 and len(json.loads(stopped.stdout)) == 2, stopped.stderr
    assert github(local, "api", endpoint).returncode == 1
    local.run("start")
    (saved,) = json.loads(github(local, "--actor", "reader", "api", endpoint).stdout)
    assert saved["state"] == "COMMENTED" and saved["body"] == "Confirmed"
    assert saved["user"]["login"] == "reviewer" and saved["commit_id"] == sha


def test_closed_match_on_later_page_blocks_recovery_without_writes(tmp_path: Path) -> None:
    local = checkout(tmp_path)
    sha = publish(local)
    draft = ("api", PULLS, "-X", "POST")
    assert github(local, *draft, data=DRAFT).returncode == 0
    assert (
        github(local, "api", PULLS + "/1", "-X", "PATCH", data={"state": "closed"}).returncode == 0
    )
    lost = github(local, *draft, "--drop-draft-reply", data=DRAFT)
    assert "EOF" in lost.stderr
    reader = ("--actor", "reader", "api")
    history = github(
        local, *reader, PULLS + "?state=all&head=local%3Afix%2Fpages", "--paginate", "--slurp"
    )
    assert history.returncode == 0, history.stderr
    [[current], [older]] = json.loads(history.stdout)
    assert current["state"] == "open" and current["number"] == 2
    assert older["state"] == "closed" and older["number"] == 1
    assert current["head"]["sha"] == older["head"]["sha"] == sha
    assert json.loads(github(local, *reader, PULLS).stdout) == [current]
    assert json.loads(github(local, *reader, PULLS + "?state=closed").stdout) == [older]
    assert json.loads(github(local, *reader, PULLS + "?head=local%3Aother").stdout) == []
    blocked = github(local, "reconcile", "fix/pages", sha)
    assert blocked.returncode == 1 and "Ambiguous or missing PR history" in blocked.stderr
    create, close, dropped = json.loads(github(local, "history").stdout)
    assert not create["dropped"] and not close["dropped"] and dropped["dropped"]


def test_isolated_reset_and_cleanup(tmp_path: Path) -> None:
    first, other = checkout(tmp_path / "first"), checkout(tmp_path / "second")
    for local in (first, other):
        publish(local)
        assert github(local, "api", PULLS, "-X", "POST", data=DRAFT).returncode == 0
    first.run("reset")
    assert json.loads(github(first, "history").stdout) == []
    assert json.loads(github(first, "api", PULLS).stdout) == []
    first.run("remove")
    assert not first.root.exists()
    assert github(first, "api", "user").returncode != 0
    assert len(json.loads(github(other, "api", PULLS).stdout)) == 1
    status = github(other, "status")
    assert status.returncode == 0, status.stderr
    info = json.loads(status.stdout)
    assert info["client"].startswith("gh version ") and info["service"] == "synthetic"
    other.run("remove")
    assert not other.root.exists()


def test_new_push_changes_open_head_and_rejects_stale_review(tmp_path: Path) -> None:
    local = checkout(tmp_path)
    original = publish(local)
    assert github(local, "api", PULLS, "-X", "POST", data=DRAFT).returncode == 0
    current = publish(local)
    updated = json.loads(github(local, "--actor", "reader", "api", PULLS + "/1").stdout)
    assert updated["head"]["sha"] == current != original
    review = {"event": "COMMENT", "body": "Old", "commit_id": original}
    stale = github(
        local, "--actor", "reviewer", "api", PULLS + "/1/reviews", "-X", "POST", data=review
    )
    assert stale.returncode == 1 and "422" in stale.stderr
    created, rejected = json.loads(github(local, "history").stdout)
    assert created["pull"]["head"]["sha"] == original
    assert rejected["outcome"] == "rejected"


def test_draft_fault_is_command_scoped(tmp_path: Path) -> None:
    local = checkout(tmp_path)
    publish(local)
    lost = github(local, "api", PULLS, "-X", "POST", "--drop-draft-reply", data=DRAFT)
    assert lost.returncode == 1 and "EOF" in lost.stderr
    close = ("api", PULLS + "/1", "-X", "PATCH")
    invalid = github(local, *close, "--drop-draft-reply", data={"state": "closed"})
    assert invalid.returncode == 2 and "draft creation" in invalid.stderr
    assert github(local, *close, data={"state": "closed"}).returncode == 0
    draft, closed = json.loads(github(local, "history").stdout)
    assert draft["dropped"] and not closed["dropped"]


def commit(local: Environment) -> str:
    subprocess.run(
        ["git", "commit", "--allow-empty", "-m", "Change"],
        cwd=local.source,
        env=local.env,
        check=True,
        capture_output=True,
    )
    return subprocess.check_output(
        ["git", "rev-parse", "HEAD"], cwd=local.source, env=local.env, text=True
    ).strip()


def test_push_history_includes_rejected_head_actor_and_destination(tmp_path: Path) -> None:
    local = checkout(tmp_path)
    old = commit(local)
    sha = commit(local)
    for args in (
        ("push", "fix/pages", old),
        ("--actor", "reader", "push", "fix/pages", sha),
        ("push", "main", sha),
        ("push", "fix:other", sha),
    ):
        result = github(local, *args)
        assert result.returncode == 1, result.stderr
    assert (
        json.loads(github(local, "api", "repos/local/source/git/matching-refs/heads/fix").stdout)
        == []
    )
    accepted = github(local, "push", "fix/pages", sha)
    assert accepted.returncode == 0, accepted.stderr
    actual = subprocess.check_output(
        ["git", "rev-parse", "refs/heads/fix/pages"], cwd=local.remote, env=local.env, text=True
    ).strip()
    assert actual == sha
    *rejected, pushed = json.loads(github(local, "history").stdout)
    assert [row["outcome"] for row in rejected] == ["rejected"] * 4
    assert pushed["outcome"] == "accepted" and pushed["sha"] == sha
    assert pushed["branch"] == "fix/pages" and pushed["method"] == "push"


def test_push_uses_the_expected_remote_head_for_updates(tmp_path: Path) -> None:
    local = checkout(tmp_path)
    old = commit(local)
    assert github(local, "push", "fix/pages", old).returncode == 0
    new = commit(local)
    update = ("push", "fix/pages", new)
    assert github(local, *update).returncode == 1
    assert github(local, *update, "--expect", new).returncode == 1
    before = github(local, "api", "repos/local/source/git/matching-refs/heads/fix")
    assert json.loads(before.stdout)[0]["object"]["sha"] == old
    assert github(local, *update, "--expect", old).returncode == 0
    after = github(local, "api", "repos/local/source/git/matching-refs/heads/fix")
    assert json.loads(after.stdout)[0]["object"]["sha"] == new
    assert github(local, "api", PULLS, "-X", "POST", data=DRAFT).returncode == 0
    assert json.loads(github(local, "api", PULLS + "/1/reviews").stdout) == []


def test_source_url_rewrite_cannot_redirect_push_to_neighbor(tmp_path: Path) -> None:
    local = checkout(tmp_path / "first")
    other = checkout(tmp_path / "other")
    sha = commit(local)
    subprocess.run(
        ["git", "config", f"url.{other.remote}.pushInsteadOf", str(local.remote)],
        env=local.env,
        cwd=local.source,
        check=True,
    )
    assert github(local, "push", "fix/pages", sha).returncode == 0
    endpoint = "repos/local/source/git/matching-refs/heads/fix"
    assert json.loads(github(other, "api", endpoint).stdout) == []
    assert json.loads(github(local, "api", endpoint).stdout)[0]["object"]["sha"] == sha
