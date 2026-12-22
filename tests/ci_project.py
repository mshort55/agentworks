"""Run CI commands against a disposable checkout with synthetic test cases."""

import os
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).parents[1]


def commit(root: Path) -> None:
    subprocess.run(["git", "add", "."], cwd=root, check=True)
    subprocess.run(
        [
            "git",
            "-c",
            "user.name=Test",
            "-c",
            "user.email=test@example.org",
            "commit",
            "-qm",
            "case",
        ],
        cwd=root,
        check=True,
    )


def checkout(tmp_path: Path) -> Path:
    root = tmp_path / "checkout"
    for name in ("__init__", "ci", "verification", "pytest_monitor"):
        path = Path("tools") / f"{name}.py"
        (root / path.parent).mkdir(exist_ok=True, parents=True)
        shutil.copyfile(ROOT / path, root / path)
    (root / "pyproject.toml").write_text("[tool.pytest.ini_options]\n")
    (root / "uv.lock").write_text("dependencies")
    (root / ".gitignore").write_text("__pycache__/\n.pytest_cache/\n")
    for group in ("unit", "fast", "connected", "private"):
        folder = root / "tests" / group
        folder.mkdir(parents=True)
        (folder / f"test_{group}.py").write_text(
            "raise RuntimeError('unexpected collection')"
            if group == "private"
            else "import os\ndef test_example(): assert 'GH_TOKEN' not in os.environ"
        )
    (root / "tests/quarantine").mkdir()
    (root / "tests/quarantine/registry.toml").touch()
    subprocess.run(["git", "init", "-q"], cwd=root, check=True)
    commit(root)
    return root


def ci(root: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-m", "tools.ci", *args],
        cwd=root,
        env=dict(os.environ, GH_TOKEN="synthetic"),
        text=True,
        capture_output=True,
        timeout=10,
    )
