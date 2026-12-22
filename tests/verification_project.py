"""Run verification against a disposable candidate with synthetic test cases."""

import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any


def run(root: Path, *command: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        command,
        cwd=root,
        env={
            "HOME": str(root.parent),
            "PATH": os.defpath,
            "PYTHONPATH": str(Path(__file__).parents[1]),
            "GIT_CONFIG_NOSYSTEM": "1",
            "PYTEST_DISABLE_PLUGIN_AUTOLOAD": "1",
            "PYTEST_ADDOPTS": os.environ.get("PYTEST_ADDOPTS", ""),
        },
        capture_output=True,
        text=True,
        timeout=10,
    )


def candidate(tmp_path: Path) -> Path:
    root = tmp_path / "candidate"
    suite = root / "tests/unit"
    suite.mkdir(parents=True)
    (root / "pyproject.toml").write_text("[tool.pytest.ini_options]\n")
    (root / "uv.lock").write_text("synthetic dependencies")
    (root / ".gitignore").write_text("__pycache__/\n")
    (suite / "test_demo.py").write_text("def test_demo(): pass\n")
    for group in ("fast", "connected"):
        directory = root / "tests" / group
        directory.mkdir()
        (directory / f"test_{group}.py").write_text(f"def test_{group}(): pass\n")
    release = root / "tests/release"
    release.mkdir()
    (release / "test_package.py").write_text("def test_package(): pass\n")
    run(root, "git", "init", "-q").check_returncode()
    commit(root)
    return root


def commit(root: Path) -> None:
    run(root, "git", "add", ".").check_returncode()
    run(
        root,
        "git",
        "-c",
        "user.name=Test",
        "-c",
        "user.email=test@example.org",
        "commit",
        "-qm",
        "fixture",
    ).check_returncode()


def verify(repo: Path, *options: str, code: int = 1) -> dict[str, Any]:
    evidence = repo.parent / "proof"
    result = run(
        repo, sys.executable, "-m", "tools.verification", "--evidence", str(evidence), *options
    )
    assert result.returncode == code, result.stdout + result.stderr
    report = evidence / "report.json"
    assert report.exists(), result.stdout + result.stderr
    assert report.stat().st_mode & 0o077 == 0
    return json.loads(report.read_text())


def release_plan(repo: Path, **changes: object) -> Path:
    (repo.parent / "reviewed").write_text("spec")
    plan = repo.parent / "release.json"
    reviewed: dict[str, Any] = dict(
        candidate=run(repo, "git", "rev-parse", "HEAD").stdout.strip(),
        required=["tests/unit", "tests/fast", "tests/connected"],
        release_checks=["tests/release"],
        inputs={"../reviewed": hashlib.sha256(b"spec").hexdigest()},
        providers=[],
        models=[],
    )
    plan.write_text(json.dumps(reviewed | changes))
    return plan
