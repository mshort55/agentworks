"""Check command selection and CI input validation."""

import shutil
from pathlib import Path

import pytest

from tests.ci_project import checkout, ci, commit

project = pytest.fixture(checkout)


def test_preview_separates_reviewed_nightly_groups(project: Path) -> None:
    for group, expected in {
        "lint": ("invoke lint", "tests.test_imports.Imports.test_lint_scope"),
        "tests": ("--require tests/unit", "--require tests/fast"),
        "connected": ("--require tests/connected",),
        "compatibility": ("tests.test_imports.Imports.test_distribution",),
        "simulations": (
            "--case test_transfer.Transfer.test_publisher_receives_only_the_verified_commit_after_restart",
            "--case test_transfer.Transfer.test_retry_waits_for_failed_publisher_cleanup",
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
        if group in {"tests", "connected"}:
            assert result.stdout.count("--require ") == len(expected)
        if group == "tests":
            assert "tests/connected" not in result.stdout
            assert "tests/infra" not in result.stdout and "--case" not in result.stdout
    assert ci(project, "tests/private", "--preview").returncode != 0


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
