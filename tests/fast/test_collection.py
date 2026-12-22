"""Exercise default discovery without importing any actual restricted cases."""

import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).parents[2]


@pytest.fixture
def project(tmp_path: Path) -> Path:
    for name in ("pyproject.toml", "conftest.py", "tools/__init__.py", "tools/pytest_monitor.py"):
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(ROOT / name, tmp_path / name)
    for group in (
        "unit",
        "fast",
        "connected",
        "workflows",
        "infrastructure",
        "private",
        "live",
        "models",
    ):
        directory = tmp_path / "tests" / group
        directory.mkdir(parents=True)
        (directory / f"test_{group}.py").write_text("def test_example(): pass\n")
    return tmp_path


def collect(path: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-m", "pytest", "--collect-only", "-q", *args],
        cwd=path,
        capture_output=True,
        text=True,
        timeout=5,
    )


@pytest.mark.parametrize("directory", [".", "tests", "tests/private"])
def test_default_collection_stays_in_reviewed_directories(project: Path, directory: str) -> None:
    result = collect(project / directory)
    assert result.returncode == 0, result.stderr
    assert {line for line in result.stdout.splitlines() if "::" in line} == {
        "tests/unit/test_unit.py::test_example",
        "tests/fast/test_fast.py::test_example",
    }


def test_explicit_connected_case_has_private_collection_and_execution(project: Path) -> None:
    shutil.copyfile(ROOT / "tests/conftest.py", project / "tests/conftest.py")
    case = "tests/connected/test_connected.py"
    (project / case).write_text("""
import os, tempfile
from pathlib import Path

assert "GH_TOKEN" not in os.environ

def test_example(tmp_path):
    assert "GH_TOKEN" not in os.environ
    assert Path.home().is_relative_to(tmp_path)
    assert Path(tempfile.gettempdir()).is_relative_to(tmp_path)
""")
    result = subprocess.run(
        [sys.executable, "-m", "pytest", "-q", f"{case}::test_example"],
        cwd=project,
        env=dict(os.environ, GH_TOKEN="canary"),
        capture_output=True,
        text=True,
        timeout=5,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "1 passed" in result.stdout


def test_missing_roots_never_widen_discovery(project: Path) -> None:
    for name in ("unit", "fast"):
        shutil.rmtree(project / "tests" / name)
    result = collect(project)
    assert result.returncode != 0
    assert "test_example" not in result.stdout
    assert "test_private.py::test_example" in collect(project / "tests", "private").stdout


def test_collection_leaves_hosted_credentials_untouched() -> None:
    script = """
import os, pytest, sys
names = ("GH_TOKEN", "AGENTWORKS_AUDIT_TOKEN", "AGENTWORKS_WORKER_CLIENT_SECRET")
result = pytest.main(["--collect-only", "-q", "tests/unit", "tests/fast"])
assert result == 0
assert all(os.environ.get(name) == "canary" for name in names)
assert not getattr(sys.modules.get("agentworks.github"), "TOKENS", {})
assert not getattr(sys.modules.get("agentworks.hosted"), "WORKER_SECRET", None)
"""
    result = subprocess.run(
        [sys.executable, "-c", script],
        cwd=ROOT,
        env=dict(
            os.environ,
            GITHUB_EVENT_NAME="push",
            GH_TOKEN="canary",
            AGENTWORKS_AUDIT_TOKEN="canary",
            AGENTWORKS_WORKER_CLIENT_SECRET="canary",
        ),
        capture_output=True,
        text=True,
        timeout=5,
    )
    assert result.returncode == 0, result.stderr


def test_default_discovery_rejects_linked_subtrees(project: Path) -> None:
    (project / "tests/fast/extra").symlink_to("../infrastructure")
    result = collect(project)
    assert result.returncode != 0
    assert "test_infrastructure.py" not in result.stdout
    assert "reviewed directories" in result.stderr
