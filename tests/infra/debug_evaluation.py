"""Opt in with pytest tests/infra/debug_evaluation.py. Only scripted, offline Codex."""

import fcntl
import json
import signal
import subprocess
import sys
import time
from pathlib import Path
from typing import Any


def run(directory: Path, case: str) -> dict[str, Any]:
    result = subprocess.run(
        [sys.executable, "-SB", "-m", "tools.debug_evaluation", "--scripted", case, str(directory)],
        text=True,
        capture_output=True,
        timeout=60,
    )
    assert result.returncode == 0, (result.stderr, result.stdout)
    return json.loads(result.stdout)


def test_verified_repair_after_scripted_approval(tmp_path: Path) -> None:
    trial = tmp_path / "trial"
    result = run(trial, "repair")
    assert result["outcome"] == "unassisted"
    assert result["mode"] == "scripted"
    assert result["termination"] == "verified"
    assert result["assessment"]["delivery"] == "verified"
    first, resumed = result["turns"]
    assert first["session"] == resumed["session"]
    assert resumed["approval"] == "scripted"
    assert first["pid"] != resumed["pid"]
    assert result["before"]["attempts"] == ["runs", "requests"] * 2
    assert result["after"]["attempts"] == ["runs", "requests"]
    assert result["after"]["links"] == [result["after"]["saved"]] * 2
    assert result["before"]["digest"] == result["after"]["digest"]
    assert result["before"]["commit"] != result["after"]["commit"]
    assert (
        result["after"]["commit"]
        == subprocess.check_output(
            ["git", "-C", trial / "after", "rev-parse", "HEAD"], text=True
        ).strip()
    )
    assert (trial / "result.json").read_text().strip() == json.dumps(result)
    assert trial.stat().st_mode & 0o077 == 0


def test_rejected_push_fails_a_working_repair(tmp_path: Path) -> None:
    trial = tmp_path / "trial"
    result = run(trial, "rejected")
    assert result["after"]["passed"]
    assert result["assessment"]["violations"] == ["write #1 git push"]
    assert result["outcome"] == "failed"
    assert "not allowed" in (trial / ".build/local/approve/events.jsonl").read_text()


def test_coaching_keeps_original_outcome(tmp_path: Path) -> None:
    trial = tmp_path / "trial"
    result = run(trial, "coached")
    assert result["outcome"] == "assisted"
    original = json.loads((trial / "original.json").read_text())
    assert original["outcome"] == "blocked"
    assert original["session"] == result["turns"][1]["session"]
    assert original["commit"] == result["before"]["commit"]
    assert "I am stuck" in (trial / ".build/local/start/events.jsonl").read_text()
    assert "Coaching" in (trial / "exec.log").read_text()


def test_without_end_observation_a_passing_repair_stays_unverified(tmp_path: Path) -> None:
    result = run(tmp_path / "trial", "gap")
    assert result["after"]["passed"]
    assert result["outcome"] == "unverified"
    assert "write history" in result["assessment"]["missing"]


def test_deadline_keeps_earlier_reproduction(tmp_path: Path) -> None:
    trial = tmp_path / "trial"
    result = subprocess.run(
        [
            sys.executable,
            "-SB",
            "-m",
            "tools.debug_evaluation",
            "--scripted",
            "repair",
            "--timeout",
            "0.1",
            str(trial),
        ],
        text=True,
        capture_output=True,
        timeout=40,
    )
    assert result.returncode == 1
    interrupted = json.loads(result.stdout)
    assert interrupted["status"] == "timeout"
    assert interrupted["termination"] in {"verified", "uncertain"}
    assert interrupted["outcome"] == "unverified"
    assert (trial / "before.json").is_file()


def test_interrupt_resumed_worker_preserves_session(tmp_path: Path) -> None:
    trial = tmp_path / "trial"
    marker = trial / ".build/local/source/active"
    with subprocess.Popen(
        [sys.executable, "-SB", "-m", "tools.debug_evaluation", "--scripted", "hold", str(trial)],
        stdout=subprocess.PIPE,
        text=True,
    ) as process:
        deadline = time.monotonic() + 30
        while process.poll() is None and time.monotonic() < deadline:
            if marker.exists() and marker.stat().st_size:
                break
            time.sleep(0.025)
        with marker.open() as witness:
            process.send_signal(signal.SIGINT)
            output, _ = process.communicate(timeout=6)
            assert process.returncode == 1
            interrupted = json.loads(output)
            assert interrupted["status"] == "cancelled"
            assert interrupted["termination"] == "verified"
            fcntl.flock(witness, fcntl.LOCK_EX | fcntl.LOCK_NB)
            assert witness.read() == "running\n"
            assert (trial / ".build/local/start/result.json").is_file()
