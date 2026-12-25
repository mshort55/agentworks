"""Check command selection and CI input validation."""

import shutil
import subprocess
from pathlib import Path

import pytest

from tests.ci_project import checkout, ci, commit
from tools import ROOT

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
            "--case test_transfer.Transfer.test_retry_waits_for_the_review_reply_even_without_a_publisher",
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


def prepare_isolation(tmp_path: Path, **env: str) -> subprocess.CompletedProcess[str]:
    # The command can only find our stand-ins, even if a fixture is missing.
    for name, body in {
        "unshare": """
echo "$1" >> probes
if [ "$1" = "$DENIED" ] && { [ ! -e profile ] || [ "$STILL_DENIED" = yes ]; }; then
    echo "unshare: write failed /proc/self/uid_map: Operation not permitted" >&2
    exit 1
fi
""",
        "sysctl": 'echo "$RESTRICTED"',
        "sudo": 'printf "%s" "$*" > privileged; /bin/cat > profile; exit ${LOADER_STATUS:-0}',
    }.items():
        path = tmp_path / name
        path.write_text(f"#!/bin/sh\n{body}\n")
        path.chmod(0o700)
    return subprocess.run(
        ["/bin/bash", ROOT / ".github/prepare-isolation.sh"],
        cwd=tmp_path,
        env={
            "PATH": str(tmp_path),
            "RUNNER_ENVIRONMENT": "github-hosted",
            "GITHUB_EVENT_NAME": "schedule",
            "GITHUB_REF": "refs/heads/main",
            "RESTRICTED": "1",
            **env,
        },
        capture_output=True,
        text=True,
        timeout=5,
    )


def test_nightly_checks_both_namespaces_without_changing_a_ready_runner(tmp_path: Path) -> None:
    result = prepare_isolation(tmp_path)
    assert result.returncode == 0, result.stderr
    assert (tmp_path / "probes").read_text().splitlines() == ["-nr", "-Urn"]
    assert not (tmp_path / "privileged").exists()


def test_nightly_rechecks_isolation_after_allowing_only_unshare(tmp_path: Path) -> None:
    result = prepare_isolation(tmp_path, DENIED="-Urn")
    assert result.returncode == 0, result.stderr
    assert "/proc/self/uid_map" in result.stderr
    assert (tmp_path / "privileged").read_text().strip() == (
        "-n /usr/sbin/apparmor_parser --add --skip-cache"
    )
    assert " ".join((tmp_path / "profile").read_text().split()) == (
        "abi <abi/4.0>, /usr/bin/unshare flags=(unconfined) { userns, }"
    )
    assert (tmp_path / "probes").read_text().splitlines() == ["-nr", "-Urn", "-nr", "-Urn"]


@pytest.mark.parametrize(
    ("settings", "attempted"),
    [
        ({"RUNNER_ENVIRONMENT": "self-hosted"}, False),
        ({"GITHUB_EVENT_NAME": "pull_request"}, False),
        ({"GITHUB_REF": "refs/heads/topic"}, False),
        ({"RESTRICTED": "0"}, False),
        ({"LOADER_STATUS": "1"}, True),
        ({"STILL_DENIED": "yes"}, True),
    ],
)
def test_nightly_reports_blocked_isolation(
    tmp_path: Path, settings: dict[str, str], attempted: bool
) -> None:
    result = prepare_isolation(tmp_path, DENIED="-nr", **settings)
    assert result.returncode != 0
    assert "/proc/self/uid_map" in result.stderr
    assert "requires user and network namespaces" in result.stderr
    assert (tmp_path / "privileged").exists() == attempted
