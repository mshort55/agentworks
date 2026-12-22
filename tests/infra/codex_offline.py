"""Opt in with pytest tests/infra/codex_offline.py on Linux with Codex and unshare."""

import fcntl
import hashlib
import json
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import pytest

from tools import ROOT
from tools.local import Environment


def start_environment(path: Path) -> Environment:
    for name in ("tools", "bin", "automation", "skills"):
        shutil.copytree(ROOT / name, path / name, ignore=shutil.ignore_patterns("__pycache__"))
    fixture = Path("tests/agentworks/acceptance/loopback.py")
    (path / fixture.parent).mkdir(parents=True)
    shutil.copyfile(ROOT / fixture, path / fixture)
    env = Environment(path)
    env.run("start")
    return env


def run(env: Environment, *args: str, expected: int = 0) -> dict[str, Any]:
    result = subprocess.run(
        [sys.executable, "-SB", "-m", "tools.local_codex", *args],
        cwd=env.worktree,
        capture_output=True,
        text=True,
        timeout=20,
    )
    assert result.returncode == expected, (result.stdout, result.stderr)
    return json.loads(result.stdout)


def test_start(tmp_path: Path) -> None:
    env = start_environment(tmp_path)
    plan = env.source / "plan.md"
    plan.write_text("Synthetic rehearsal.\n")
    started = run(env, "start")
    assert started["mode"] == "scripted"
    assert started["interfaces"] == ["lo"]
    assert started["client"].startswith("codex-cli ")
    assert started["exit_code"] == 0
    assert started["termination"] == "verified"
    assert started["pid"] > 1 and started["executable"] == str(
        Path(shutil.which("codex") or "").resolve()
    )
    evidence = Path(started["evidence"])
    assert evidence.is_relative_to(env.root) and evidence.stat().st_mode & 0o077 == 0
    events = [json.loads(line) for line in (evidence / "events.jsonl").read_text().splitlines()]
    assert events[0]["thread_id"] == started["session"]
    assert events[-1]["type"] == "turn.completed"
    assert any(
        event["type"] == "item.completed"
        and event["item"]["type"] == "command_execution"
        and event["item"]["aggregated_output"] == plan.read_text()
        for event in events
    )


def test_resume(tmp_path: Path) -> None:
    env = start_environment(tmp_path)
    first = run(env, "start")
    assert "ask-agentworks" in first["available_skills"]
    assert first["observed_skill_use"] == []
    resumed = run(env, "resume", first["session"])
    assert resumed["session"] == first["session"]
    assert resumed["observed_skill_use"] == ["ask-agentworks"]
    helper = env.candidate / "skills/ask-agentworks/recommend.py"
    assert resumed["entrypoint_sha256"] == hashlib.sha256(helper.read_bytes()).hexdigest()
    assert "grill-with-docs" in (Path(resumed["evidence"]) / "events.jsonl").read_text()


def test_only_the_pending_decision_reaches_the_intended_session(tmp_path: Path) -> None:
    env = start_environment(tmp_path)
    plan = env.source / "plan.md"
    initial = plan.read_text()
    first = run(env, "start")
    other = run(env, "start")

    def approve(session: str, decision: dict[str, Any], expected: int) -> dict[str, Any]:
        return run(
            env,
            "approve",
            session,
            "--nonce",
            decision["nonce"],
            "--revision",
            decision["revision"],
            expected=expected,
        )

    assert approve(other["session"], first, 1)["status"] == "rejected"
    assert approve(first["session"], first | {"revision": "stale"}, 1)["status"] == "rejected"
    assert plan.read_text() == initial
    fresh = run(env, "resume", first["session"])
    assert approve(first["session"], first, 1)["status"] == "rejected"
    accepted = approve(first["session"], fresh, 0)
    assert accepted["session"] == first["session"]
    assert accepted["approval"] == "scripted"
    assert accepted["observed_skill_use"] == []
    assert approve(first["session"], first, 1)["status"] == "rejected"
    assert approve(other["session"], other, 1)["status"] == "rejected"
    assert plan.read_text() == initial + "Scripted rehearsal only.\n"


def test_timeout_under_frozen_workflow_time(tmp_path: Path) -> None:
    env = start_environment(tmp_path)
    started = time.monotonic()
    client = subprocess.run(
        [
            sys.executable,
            "-SB",
            "-c",
            "import runpy,time; time.time=lambda:0; runpy.run_module('tools.local_codex', run_name='__main__')",
            "start",
            "--hold",
            "--timeout",
            "3",
        ],
        cwd=env.worktree,
        capture_output=True,
        text=True,
        timeout=10,
    )
    assert client.returncode == 1, client.stderr
    assert 3 <= time.monotonic() - started < 8
    result = json.loads(client.stdout)
    assert result["status"] == "timeout"
    assert result["termination"] == "verified"
    assert result["exit_code"] != 0
    with (env.source / "active").open() as marker:
        fcntl.flock(marker, fcntl.LOCK_EX | fcntl.LOCK_NB)
        assert marker.read() == "running\n"
    assert (Path(result["evidence"]) / "events.jsonl").is_file()


def test_interrupt_a_running_tool(tmp_path: Path) -> None:
    env = start_environment(tmp_path)
    marker = env.source / "active"
    with subprocess.Popen(
        [sys.executable, "-SB", "-m", "tools.local_codex", "start", "--hold", "--timeout", "10"],
        cwd=env.worktree,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    ) as client:
        deadline = time.monotonic() + 6
        while (not marker.exists() or not marker.stat().st_size) and time.monotonic() < deadline:
            time.sleep(0.02)
        with marker.open() as witness:
            try:
                fcntl.flock(witness, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                client.send_signal(signal.SIGINT)
            else:
                raise AssertionError("Missing live tool")
            output, _ = client.communicate(timeout=5)
            assert client.returncode == 1
            stopped = json.loads(output)
            assert stopped["status"] == "cancelled"
            assert stopped["termination"] == "verified"
            assert stopped["exit_code"] != 0
            fcntl.flock(witness, fcntl.LOCK_EX | fcntl.LOCK_NB)
            assert witness.read() == "running\n"
            assert (Path(stopped["evidence"]) / "events.jsonl").is_file()


def test_killed_launcher_preserves_lease_until_tool_deadline(tmp_path: Path) -> None:
    env = start_environment(tmp_path)
    marker = env.source / "active"
    deadline = time.monotonic() + 5
    with subprocess.Popen(
        [sys.executable, "-SB", "-m", "tools.local_codex", "start", "--hold", "--timeout", "5"],
        cwd=env.worktree,
        stdout=subprocess.DEVNULL,
    ) as client:
        while not marker.exists() or not marker.stat().st_size:
            assert time.monotonic() < deadline and client.poll() is None
            time.sleep(0.02)
        with marker.open() as witness:
            with pytest.raises(BlockingIOError):
                fcntl.flock(witness, fcntl.LOCK_EX | fcntl.LOCK_NB)
            client.kill()
            client.wait(timeout=2)
            for action in ("stop", "reset", "remove"):
                with pytest.raises(BlockingIOError):
                    env.run(action)
            while True:
                try:
                    stopped = env.run("stop")
                    break
                except BlockingIOError:
                    assert time.monotonic() < deadline + 3
            assert stopped["termination"] == "verified"
            fcntl.flock(witness, fcntl.LOCK_EX | fcntl.LOCK_NB)
            assert witness.read() == "running\n"
            [result] = env.root.glob("codex-*/result.json")
            assert json.loads(result.read_text())["status"] == "timeout"


def test_incomplete_session_keeps_private_diagnostics(tmp_path: Path) -> None:
    env = start_environment(tmp_path)
    # Force an ordinary command failure without replacing the client.
    marker = env.source / "active"
    marker.write_text("Existing file")
    failed = run(env, "start", "--hold", expected=1)
    assert failed["status"] == "failed"
    assert failed["mode"] == "scripted"
    assert failed["exit_code"] != 0
    assert (Path(failed["evidence"]) / "events.jsonl").is_file()
    assert marker.read_text() == "Existing file"
