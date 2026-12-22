"""Check changed coverage on disposable sources with known gaps."""

import os
import subprocess
import sys
from pathlib import Path


def test_report_counts_changed_branches_and_unvisited_code(tmp_path: Path) -> None:
    def git(*args: str) -> str:
        return subprocess.check_output(["git", *args], cwd=tmp_path, text=True).strip()

    git("init", "-q")
    source = tmp_path / "automation"
    source.mkdir()
    target = source / "sample.py"
    target.write_text("def choose(value):\n    return False\n")
    git("add", ".")
    base = git("write-tree")
    target.write_text("def choose(value):\n    if value:\n        return True\n    return False\n")
    (source / "unused.py").write_text("never = 1\n")
    (tmp_path / "test_sample.py").write_text(
        "from automation.sample import choose\n\ndef test_choose():\n    assert choose(True)\n"
    )
    root = Path(__file__).parents[2]
    report = subprocess.run(
        [sys.executable, "-m", "tools.test_coverage", base, "test_sample.py"],
        cwd=tmp_path,
        env=dict(os.environ, PYTHONPATH=str(root)),
        capture_output=True,
        text=True,
        check=True,
    )
    assert "Overall lines 3/5, branches 1/2" in report.stdout
    assert "Changed lines 2/3, branches 1/2" in report.stdout
    assert "automation/unused.py" in report.stdout


def test_coverage_preserves_no_tests_selected(tmp_path: Path) -> None:
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    base = subprocess.check_output(["git", "write-tree"], cwd=tmp_path, text=True).strip()
    (tmp_path / "tools").mkdir()
    (tmp_path / "tools/unused.py").write_text("never = 1\n")
    (tmp_path / "test_empty.py").touch()
    root = Path(__file__).parents[2]
    report = subprocess.run(
        [sys.executable, "-m", "tools.test_coverage", base, "test_empty.py"],
        cwd=tmp_path,
        env=dict(os.environ, PYTHONPATH=str(root)),
        capture_output=True,
        text=True,
    )
    assert report.returncode == 5
    assert "Changed lines 0/1, branches 0/0" in report.stdout
