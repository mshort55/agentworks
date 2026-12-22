"""Observe the same pytest command and private records as a developer."""

import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any


def run_check(root: Path, source: str, *options: str) -> subprocess.CompletedProcess[str]:
    suite = root / "tests/unit"
    suite.mkdir(parents=True, exist_ok=True)
    (suite / "test_demo.py").write_text(source)
    (root / "pyproject.toml").write_bytes(
        (Path(__file__).parents[2] / "pyproject.toml").read_bytes()
    )
    return subprocess.run(
        [sys.executable, "-m", "pytest", "-p", "tools.pytest_monitor", "-q", *options],
        cwd=root,
        env={
            "HOME": str(root),
            "PATH": os.defpath,
            "PYTHONPATH": str(Path(__file__).resolve().parents[2]),
            "PYTEST_DISABLE_PLUGIN_AUTOLOAD": "1",
        },
        text=True,
        capture_output=True,
        timeout=10,
    )


def records(root: Path) -> list[dict[str, Any]]:
    (report,) = (root / ".build/pytest").glob("*.jsonl")
    assert report.stat().st_mode & 0o077 == 0
    return [json.loads(line) for line in report.read_text().splitlines()]


def test_selected_case_and_runner_costs(tmp_path: Path) -> None:
    result = run_check(
        tmp_path,
        """
def test_a():
    pass
def test_b():
    assert False
""",
        "-k",
        "test_a",
    )
    assert result.returncode == 0, result.stderr
    assert "slowest: uv run pytest tests/unit/test_demo.py::test_a\n" in result.stdout
    selection, case, summary = records(tmp_path)
    assert selection["selected"] == ["tests/unit/test_demo.py::test_a"]
    assert case["outcome"] == "passed"
    assert summary["completed"] == 1
    assert summary["candidate"] == "unavailable"
    assert summary["cpu_seconds"] >= summary["children_cpu_seconds"] >= 0
    assert summary["peak_rss_kib"] > 0
    assert summary["wall_seconds"] >= summary["startup_seconds"] > 0
    assert summary["first_failure_seconds"] is None
    assert case["setup"] + case["execution"] + case["cleanup"] > 0


def test_failed_parameter_can_be_rerun_without_copying_credentials(tmp_path: Path) -> None:
    source = """
import pytest

@pytest.mark.parametrize("value", ["canary-test-secret", "ok"])
def test_a(value):
    assert value == "ok"
"""
    result = run_check(tmp_path, source)
    assert result.returncode == 1
    report = records(tmp_path)
    assert "canary-test-secret" not in json.dumps(report)
    assert report[-1]["first_failure_seconds"] > 0
    command = result.stdout.split("first failure: uv run pytest ")[1].splitlines()[0]
    assert "canary-test-secret" not in command
    assert not (tmp_path / ".pytest_cache").exists()
    assert "canary-test-secret" not in result.stdout + result.stderr
    repeated = run_check(tmp_path, source, *command.split())
    assert repeated.returncode == 1
    assert "1 failed, 1 deselected" in repeated.stdout


def test_advisory_target_and_measured_counters(tmp_path: Path) -> None:
    result = run_check(
        tmp_path,
        """
import subprocess
import sys

def test_slow(record_property):
    record_property("cache_hit", 2)
    record_property("cache_miss", 1)
    record_property("retry", 1)
    record_property("unrelated", "canary-test-secret")
    subprocess.run([sys.executable, "-c", "import time; time.sleep(0.012)"], check=True)
""",
        "--child-cpu",
    )
    assert result.returncode == 0, result.stderr
    assert "advisory" in result.stdout
    _, case, summary = records(tmp_path)
    assert case["children_cpu_seconds"] > 0
    assert summary["children_cpu_seconds"] >= case["children_cpu_seconds"]
    assert summary["largest_child_rss_kib"] > 0
    assert summary["slow"] == 1
    assert summary["cache_hits"] == 2
    assert summary["cache_misses"] == 1
    assert summary["retries"] == 1
    assert "canary-test-secret" not in json.dumps(case)


def test_interrupted_check_keeps_completed_and_partial_cases_distinct(tmp_path: Path) -> None:
    result = run_check(
        tmp_path,
        """
def test_done():
    pass

def test_interrupted():
    raise KeyboardInterrupt()
""",
    )
    assert result.returncode == 2
    selection, case, partial, summary = records(tmp_path)
    assert len(selection["selected"]) == 2
    assert case["outcome"] == "passed"
    assert partial["interrupted"] == "tests/unit/test_demo.py::test_interrupted"
    assert summary["completed"] == 1
    assert summary["exitstatus"] == 2


def test_unavailable_private_storage_does_not_replace_test_verdict(tmp_path: Path) -> None:
    (tmp_path / ".build").symlink_to(tmp_path, target_is_directory=True)
    result = run_check(tmp_path, "def test_a(): assert False")
    assert result.returncode == 1
    assert "detail: unavailable" in result.stdout
    assert not (tmp_path / "pytest").exists()


def test_first_failure_is_actionable_before_a_later_interrupt(tmp_path: Path) -> None:
    result = run_check(
        tmp_path,
        """
import pytest

@pytest.fixture
def broken():
    pytest.fail("synthetic error")

def test_failed_setup(broken):
    pass

def test_interrupt():
    print("about to interrupt")
    raise KeyboardInterrupt()
""",
        "-s",
    )
    assert result.returncode == 2
    _, failure, case, _, summary = records(tmp_path)
    assert failure["phase"] == "setup"
    assert summary["first_failure_seconds"] == failure["seconds"]
    assert case["outcome"] == "failed"
    assert case["execution"] is None
    assert result.stdout.index("first failure: uv run pytest") < result.stdout.index(
        "about to interrupt"
    )
