"""Exercise the same commands as CI on a tiny synthetic candidate."""

import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).parents[2]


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


@pytest.fixture
def project(tmp_path: Path) -> Path:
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


def test_required_selection_is_public_and_rejects_skips(project: Path) -> None:
    result = ci(project, "tests")
    assert result.returncode == 0, result.stdout + result.stderr
    assert "2 completed" in result.stdout
    (project / "tests/fast/test_fast.py").write_text(
        "import pytest\ndef test_example(): pytest.skip('unavailable')"
    )
    commit(project)
    result = ci(project, "tests")
    assert result.returncode != 0 and "unmet" in result.stdout


def test_connected_selection_requires_an_independent_pass(project: Path) -> None:
    result = ci(project, "connected")
    assert result.returncode == 0, result.stdout + result.stderr
    assert "1 completed" in result.stdout
    (project / "tests/connected/test_connected.py").write_text(
        "import pytest\ndef test_example(): pytest.skip('unavailable')"
    )
    commit(project)
    result = ci(project, "connected")
    assert result.returncode != 0 and "unmet" in result.stdout


def test_preview_separates_reviewed_nightly_groups(project: Path) -> None:
    for group, expected in {
        "lint": ("invoke lint", "tests.test_imports.Imports.test_lint_scope"),
        "tests": ("--require tests/unit", "--require tests/fast"),
        "connected": ("--require tests/connected",),
        "compatibility": ("tests.test_imports.Imports.test_distribution",),
        "simulations": (
            "--case test_transfer.Transfer.test_publisher_receives_only_the_verified_commit_after_restart",
        ),
        "installation": ("--require tests/infra/test_installation.py",),
        "activation": (
            "unshare -nr",
            "--case tests.test_install.Install.test_interrupted_activation",
        ),
        "github": ("--require tests/infra/test_local_github.py",),
        "worker": ("unshare -nr", "--require tests/infra/worker_offline.py"),
    }.items():
        result = ci(project, group, "--preview")
        assert result.returncode == 0, result.stderr
        assert all(word in result.stdout for word in expected)
        assert "verify-agentworks" not in result.stdout
        assert "test_lifecycle" not in result.stdout
        assert "test_guided_cache" not in result.stdout
        assert "test_coexistence" not in result.stdout
        if group == "tests":
            assert "tests/connected" not in result.stdout
            assert "tests/infra" not in result.stdout and "--case" not in result.stdout
    assert ci(project, "tests/private", "--preview").returncode != 0


def test_quarantine_failure_stays_visible_and_separate(project: Path) -> None:
    directory = project / "tests/quarantine"
    (directory / "test_problem.py").write_text("def test_problem(): assert False")
    (directory / "registry.toml").write_text("""
["test_problem.py"]
owner = "installer maintainers"
reason = "intermittent failure"
remove_when = "verified fix"
replacement = "tests/unit/test_unit.py::test_example"
""")
    commit(project)
    result = ci(project, "tests")
    assert result.returncode == 0 and "2 completed" in result.stdout
    assert "test_problem.py::test_problem" not in result.stdout
    diagnostic = ci(project, "quarantine")
    assert diagnostic.returncode != 0 and "unmet" in diagnostic.stdout
    assert "test_problem.py::test_problem" in diagnostic.stdout
    assert "installer maintainers" in diagnostic.stdout


@pytest.mark.parametrize(
    "owner,replacement",
    [
        ("", "tests/unit/test_unit.py::test_example"),
        ("team", "tests/unit/test_unit.py::test_missing"),
    ],
)
def test_quarantine_requires_owned_replacement_in_pr_proof(
    project: Path, owner: str, replacement: str
) -> None:
    directory = project / "tests/quarantine"
    (directory / "test_problem.py").write_text("def test_problem(): pass")
    (directory / "registry.toml").write_text(f"""
["test_problem.py"]
owner = "{owner}"
reason = "intermittent failure"
remove_when = "verified fix"
replacement = "{replacement}"
""")
    commit(project)
    result = ci(project, "tests")
    assert result.returncode != 0
    assert "quarantine" in (result.stdout + result.stderr).lower()


def test_redirected_directory_blocks_ci_before_collection(project: Path) -> None:
    fast = project / "tests/fast"
    shutil.rmtree(fast)
    fast.symlink_to("private", target_is_directory=True)
    commit(project)
    result = ci(project, "tests")
    assert result.returncode != 0
    assert "redirected" in result.stderr
    assert "unexpected collection" not in result.stdout
