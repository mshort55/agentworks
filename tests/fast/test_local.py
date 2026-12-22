"""Drive a disposable checkout from fresh clients with synthetic user settings."""

import json
import shutil
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

from tools import ROOT

GIT_ENV = {"GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": "/dev/null"}


def checkout(path: Path) -> Path:
    for name in ("bin", "automation", "skills", "tools"):
        shutil.copytree(ROOT / name, path / name, ignore=shutil.ignore_patterns("__pycache__"))
    return path


def invoke(path: Path, operation: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-ISB", path / "bin/agentworks", "local", operation, "--json"],
        cwd=path,
        text=True,
        capture_output=True,
        timeout=5,
        env={"HOME": str(path.parent), "GIT_AUTHOR_EMAIL": "real@example.invalid"},
    )


def local(path: Path, operation: str) -> dict[str, Any]:
    result = invoke(path, operation)
    assert result.returncode == 0, (result.stdout, result.stderr)
    return json.loads(result.stdout)


def test_start_executes_candidate_in_private_repository(tmp_path: Path) -> None:
    worktree = checkout(tmp_path / "checkout")
    settings = tmp_path / ".gitconfig"
    settings.write_text("invalid global config")
    release = tmp_path / ".local/bin/agentworks"
    release.parent.mkdir(parents=True)
    release.write_text("installed")
    state = local(worktree, "start")
    assert state["ready"] and state["mode"] == "reduced"
    assert "grill-with-docs" in state["advice"]
    home = Path(state["home"])
    assert home.is_relative_to(worktree) and home.stat().st_mode & 0o077 == 0
    source = Path(state["source"])
    assert source.is_relative_to(worktree)
    git = ["git", "-C", str(source)]
    assert (
        subprocess.check_output([*git, "log", "-1", "--format=%ae"], text=True, env=GIT_ENV).strip()
        == state["identity"]
    )
    assert Path(
        subprocess.check_output(
            [*git, "remote", "get-url", "origin"], text=True, env=GIT_ENV
        ).strip()
    ) == Path(state["remote"])
    assert settings.read_text() == "invalid global config" and release.read_text() == "installed"


def test_fresh_client_reads_executed_revisions_and_limits(tmp_path: Path) -> None:
    repo = checkout(tmp_path / "checkout")
    started = local(repo, "start")
    assert local(repo, "status") == started
    processes = started["processes"]
    assert {p["command"] for p in processes} == {
        "agentworks submit (declined)",
        "ask-agentworks/recommend.py",
    }
    assert all(p["pid"] > 0 and p["exited"] for p in processes)
    assert all(len(p["code"]) == 64 and len(p["skills"]) == 64 for p in processes)
    assert set(started["unavailable"]) >= {
        "Docker",
        "OpenShell",
        "GitHub",
        "Jira",
        "Codex",
        "Actions",
    }
    assert "grill-with-docs" in started["available_skills"]
    assert started["observed_skill_use"] == []
    assert local(repo, "logs")["history"][-1]["processes"] == processes
    assert local(repo, "start")["experiment"] == started["experiment"]


def test_refresh_identifies_new_experiment_and_retains_pinned_bytes(tmp_path: Path) -> None:
    repo = checkout(tmp_path / "checkout")
    old = local(repo, "start")
    marker = Path(old["source"]) / "work"
    marker.write_text("keep")
    for filename in ("automation/agentworks/cli.py", "skills/ask-agentworks/recommend.py"):
        with (repo / filename).open("a") as f:
            f.write("\n# refresh\n")
    status = local(repo, "status")
    assert status["stale"] == ["code", "skills"]
    assert status["processes"] == old["processes"]
    new = local(repo, "refresh")
    assert new["experiment"] != old["experiment"] and new["stale"] == []
    assert new["processes"][0]["code"] != old["processes"][0]["code"]
    assert new["processes"][1]["skills"] != old["processes"][1]["skills"]
    assert "# refresh" not in (Path(old["candidate"]) / filename).read_text()
    assert "# refresh" in (Path(new["candidate"]) / filename).read_text()
    assert marker.read_text() == "keep"
    assert len(local(repo, "logs")["history"]) == 2


def test_reset_recreates_inputs_without_touching_another_worktree(tmp_path: Path) -> None:
    first = checkout(tmp_path / "first")
    second = checkout(tmp_path / "second")
    initial = local(first, "start")
    other = local(second, "start")
    assert initial["identity"] != other["identity"]
    source = Path(initial["source"])
    head = ["git", "-C", str(source), "rev-parse", "HEAD"]
    seed = subprocess.check_output(head, env=GIT_ENV)
    (source / "plan.md").write_text("discard")
    (first / "edits").write_text("preserve")
    neighbor = Path(other["source"]) / "plan.md"
    neighbor.write_text("preserve too")
    reset = local(first, "reset")
    assert reset["experiment"] != initial["experiment"]
    assert "model charges" in reset["limits"] and "external" in reset["limits"]
    assert subprocess.check_output(head, env=GIT_ENV) == seed
    assert (source / "plan.md").read_text() != "discard"
    assert (first / "edits").read_text() == "preserve"
    assert local(second, "status") == other
    assert neighbor.read_text() == "preserve too"


def test_stopped_environment_remains_inspectable_until_removed(tmp_path: Path) -> None:
    worktree = checkout(tmp_path / "checkout")
    initial = local(worktree, "start")
    source = Path(initial["source"])
    (source / "edit").write_text("keep")
    stopped = local(worktree, "stop")
    assert stopped["termination"] == "verified" and not stopped["ready"]
    assert local(worktree, "status") == stopped
    assert local(worktree, "logs")["history"][0]["experiment"] == initial["experiment"]
    assert local(worktree, "start")["experiment"] == initial["experiment"]
    assert (source / "edit").read_text() == "keep"
    assert local(worktree, "remove")["removed"]
    assert not source.exists() and not Path(initial["home"]).exists()
    assert local(worktree, "remove")["removed"]


def test_remove_waits_for_surviving_process_after_interruption(tmp_path: Path) -> None:
    repo = checkout(tmp_path / "checkout")
    running = tmp_path / "started"
    done = tmp_path / "finish"
    (repo / "skills/ask-agentworks/recommend.py").write_text(
        "import time, pathlib\n"
        f"pathlib.Path({str(running)!r}).touch()\n"
        "limit = time.monotonic() + 5\n"
        f"while not pathlib.Path({str(done)!r}).exists() and time.monotonic() < limit: time.sleep(.01)\n"
    )
    command = [sys.executable, "-ISB", str(repo / "bin/agentworks"), "local"]
    with subprocess.Popen([*command, "start"], env={}) as client:
        try:
            deadline = time.monotonic() + 3
            while not running.exists():
                assert time.monotonic() < deadline
                time.sleep(0.01)
            client.kill()
            client.wait(timeout=2)
            blocked = invoke(repo, "remove")
            assert blocked.returncode != 0
            assert json.loads(blocked.stdout)["termination"] == "uncertain"
        finally:
            done.touch()
    for _ in range(20):
        removed = invoke(repo, "remove")
        if removed.returncode == 0:
            break
        time.sleep(0.01)
    else:
        raise AssertionError("Environment still busy after foreground process exited")
    assert json.loads(removed.stdout)["removed"]


def test_refresh_refuses_redirected_candidate_storage(tmp_path: Path) -> None:
    repo = checkout(tmp_path / "checkout")
    state = local(repo, "start")
    storage = Path(state["candidate"]).parent
    storage.rename(storage.with_name("old"))
    foreign = tmp_path / "other"
    foreign.mkdir()
    storage.symlink_to(foreign)
    result = invoke(repo, "refresh")
    assert result.returncode != 0
    assert "error" in json.loads(result.stdout)
    assert not list(foreign.iterdir())
    assert local(repo, "remove")["removed"] and foreign.exists()


def test_changed_candidate_blocks_work_until_refreshed(tmp_path: Path) -> None:
    repo = checkout(tmp_path / "checkout")
    state = local(repo, "start")
    (Path(state["candidate"]) / "bin/agentworks").write_text("modified")
    changed = local(repo, "status")
    assert not changed["ready"] and "refresh" in changed["blocker"]
    assert local(repo, "refresh")["ready"]


def test_human_status_identifies_processes_and_next_step(tmp_path: Path) -> None:
    repo = checkout(tmp_path / "checkout")
    state = local(repo, "start")
    (repo / "skills/ask-agentworks/recommend.py").write_text("print('future')")
    output = subprocess.check_output(
        [sys.executable, "-ISB", repo / "bin/agentworks", "local", "status"],
        text=True,
        timeout=3,
        env={},
    )
    assert "stale skills" in output and "local refresh" in output
    assert "reduced" in output and "GitHub" in output and state["experiment"] in output
    for process in state["processes"]:
        assert str(process["pid"]) in output and process["skills"] in output


def test_refresh_requires_proof_of_declined_submission(tmp_path: Path) -> None:
    repo = checkout(tmp_path / "checkout")
    started = local(repo, "start")
    (repo / "bin/agentworks").write_text(
        "import sys\n"
        "if sys.argv[1:2] == ['submit']: raise SystemExit(0)\n"
        + (repo / "bin/agentworks").read_text()
    )
    changed = invoke(repo, "refresh")
    assert changed.returncode != 0 and "submit" in json.loads(changed.stdout)["error"]
    assert local(repo, "status")["experiment"] == started["experiment"]


def test_remove_does_not_delete_an_unowned_directory(tmp_path: Path) -> None:
    from tools.local import Environment

    local_env = Environment(tmp_path)
    local_env.root.mkdir(mode=0o700, parents=True)
    existing = local_env.root / "important"
    existing.write_text("preserve")
    try:
        local_env.run("remove")
    except ValueError as exc:
        assert "unowned" in str(exc)
    else:
        raise AssertionError("Expected refusal for an unowned directory")
    assert existing.read_text() == "preserve"


def test_interrupted_removal_can_be_repeated(tmp_path: Path) -> None:
    repo = checkout(tmp_path / "checkout")
    state = local(repo, "start")
    # Interrupt cleanup after the disposable tree has gone.
    shutil.rmtree(Path(state["home"]).parent)
    assert local(repo, "remove")["removed"]
    assert local(repo, "start")["ready"]


def test_detached_probe_child_prevents_verified_stop_and_reset(tmp_path: Path) -> None:
    repo = checkout(tmp_path / "checkout")
    started = local(repo, "start")
    done = tmp_path / "finish"
    running = tmp_path / "running"
    script = (
        "import pathlib, time\n"
        f"pathlib.Path({str(running)!r}).touch()\n"
        "deadline = time.monotonic() + 6\n"
        f"while not pathlib.Path({str(done)!r}).exists() and time.monotonic() < deadline: time.sleep(.01)\n"
    )
    (repo / "skills/ask-agentworks/recommend.py").write_text(
        "import subprocess, sys\n"
        f"subprocess.Popen([sys.executable, '-c', {script!r}], start_new_session=True, "
        "stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)\n"
        "print('done')\n"
    )
    command = [sys.executable, "-ISB", repo / "bin/agentworks", "local", "refresh"]
    with subprocess.Popen(command, env={}, stdout=subprocess.DEVNULL) as client:
        try:
            deadline = time.monotonic() + 3
            while not running.exists():
                assert time.monotonic() < deadline
                time.sleep(0.01)
            client.kill()
            client.wait(timeout=2)
            for operation in ("stop", "reset", "remove"):
                result = invoke(repo, operation)
                assert result.returncode != 0
                assert json.loads(result.stdout)["termination"] == "uncertain"
        finally:
            done.touch()
    deadline = time.monotonic() + 2
    while (result := invoke(repo, "status")).returncode:
        assert time.monotonic() < deadline
        time.sleep(0.01)
    assert json.loads(result.stdout)["experiment"] == started["experiment"]
    assert local(repo, "stop")["termination"] == "verified"


def test_interruption_during_initialization_permits_removal(tmp_path: Path) -> None:
    repo = checkout(tmp_path / "checkout")
    # Simulate process death on the first file open after creating the local directory.
    script = """
import os, runpy, sys
from pathlib import Path
root = Path(".build/local")
def interrupt(event, args):
    if event == "open" and root.exists():
        os._exit(42)
sys.addaudithook(interrupt)
sys.argv = ["bin/agentworks", "local", "start"]
runpy.run_path("bin/agentworks", run_name="__main__")
"""
    result = subprocess.run([sys.executable, "-ISB", "-c", script], cwd=repo, env={}, timeout=3)
    assert result.returncode == 42
    assert local(repo, "remove")["removed"]
    assert local(repo, "start")["ready"]


def test_status_requires_synthetic_identity_and_functioning_git_repositories(
    tmp_path: Path,
) -> None:
    repo = checkout(tmp_path / "checkout")
    state = local(repo, "start")
    config = Path(state["home"]) / ".gitconfig"
    original = config.read_bytes()
    config.unlink()
    missing = local(repo, "status")
    assert not missing["ready"] and "identity" in missing["blocker"]
    config.write_bytes(original)
    assert local(repo, "status")["ready"]
    remote = Path(state["remote"])
    shutil.rmtree(remote)
    remote.mkdir()
    unavailable = local(repo, "status")
    assert not unavailable["ready"] and "Git" in unavailable["blocker"]
    assert local(repo, "reset")["ready"]
