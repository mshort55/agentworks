"""Exercise default discovery without importing any actual restricted cases."""

import shutil
import subprocess
import sys
from pathlib import Path


def test_default_collection_stays_in_reviewed_directories(tmp_path: Path) -> None:
    shutil.copyfile(Path(__file__).parents[2] / "pyproject.toml", tmp_path / "pyproject.toml")
    for group in ("unit", "fast", "workflows", "infrastructure", "private", "live", "models"):
        directory = tmp_path / "tests" / group
        directory.mkdir(parents=True)
        (directory / f"test_{group}.py").write_text("def test_example(): pass\n")
    result = subprocess.run(
        [sys.executable, "-m", "pytest", "--collect-only", "-q"],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        check=True,
    )
    assert {line for line in result.stdout.splitlines() if "::" in line} == {
        "tests/unit/test_unit.py::test_example",
        "tests/fast/test_fast.py::test_example",
    }
