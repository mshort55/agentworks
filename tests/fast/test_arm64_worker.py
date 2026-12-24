"""Stage an ARM64 worker from a disposable local Jira checkout."""

import json
import os
import re
import subprocess
import sys
from pathlib import Path
from unittest.mock import patch

import pytest

from automation.agentworks.contracts import JsonObject
from automation.agentworks.hosted import Blocked
from tools import ROOT, arm64_worker


def git_bytes(repo: Path, *args: str) -> bytes:
    return subprocess.check_output(
        ["git", "-c", "user.name=Test", "-c", "user.email=test@example.test", *args],
        cwd=repo,
        env=dict(HOME=str(repo.parent), GIT_CONFIG_NOSYSTEM="1", GIT_ALLOW_PROTOCOL=""),
        timeout=5,
    )


def git(repo: Path, *args: str) -> str:
    return git_bytes(repo, *args).decode().strip()


@pytest.fixture
def checkout(tmp_path: Path) -> Path:
    repo = tmp_path / "repo"
    repo.mkdir()
    git(repo, "init", "-q", "--template=")
    package = repo / "jira_mcp_server"
    package.mkdir()
    for name in ["__init__", "client", "config", "main", "server"]:
        (package / f"{name}.py").write_text("# approved\n")
    for name in ["README.md", "LICENSE", "pyproject.toml", "unrelated", "jira_mcp_server/.env"]:
        (repo / name).touch()
    git(repo, "add", ".")
    git(repo, "commit", "-qm", "Fixture")
    return repo


def release(version: str = "9.8.7", checksum: str = "a" * 64) -> JsonObject:
    name = "codex-package-aarch64-unknown-linux-musl.tar.gz"
    return dict(
        tag_name=f"rust-v{version}",
        draft=False,
        prerelease=False,
        assets=[dict(name=name, state="uploaded", digest="sha256:" + checksum)],
    )


def stage(repo: Path, revision: str, output: Path, metadata: JsonObject) -> str:
    curl = output.parent / "curl"
    curl.write_text(f"#!/bin/sh\necho '{json.dumps(metadata)}'\n")
    curl.chmod(0o700)
    env = dict(HOME=str(output.parent), PATH=str(output.parent), GIT_CONFIG_NOSYSTEM="1")
    with patch.dict(os.environ, env, clear=True):
        return arm64_worker.stage(repo, revision, output)


def test_only_pinned_files_enter_the_worker_build(checkout: Path, tmp_path: Path) -> None:
    output = tmp_path / "context"
    revision = git(checkout, "rev-parse", "HEAD")
    (checkout / "jira_mcp_server/main.py").write_text("# local edit\n")
    (checkout / "jira_mcp_server/local.py").touch()
    result = stage(checkout, revision, output, release())
    assert re.fullmatch("[a-f0-9]{64}", result)
    assert (output / "jira/jira_mcp_server/main.py").read_text() == "# approved\n"
    assert {str(p.relative_to(output)) for p in output.rglob("*") if p.is_file()} == {
        "check.sh",
        "Dockerfile",
        "jira.lock",
        "jira/LICENSE",
        "jira/README.md",
        "jira/pyproject.toml",
        *[
            f"jira/jira_mcp_server/{name}.py"
            for name in ("__init__", "client", "main", "config", "server")
        ],
    }
    assert (output / "jira.lock").read_bytes() == git_bytes(
        ROOT, "--no-replace-objects", "show", "HEAD:automation/worker/jira.lock"
    )
    recipe = (output / "Dockerfile").read_text()
    assert "COPY jira /src" in recipe
    assert "rust-v9.8.7/codex-package-aarch64-unknown-linux-musl.tar.gz" in recipe
    assert "a" * 64 in recipe
    assert "x86_64" not in recipe
    assert "RUN --network=none /opt/jira" in recipe
    assert "RUN --network=none python3 -I" in recipe


def test_worker_binds_the_reviewed_jira_commit(checkout: Path, tmp_path: Path) -> None:
    revision = git(checkout, "rev-parse", "HEAD")
    first = stage(checkout, revision, tmp_path / "first", release())
    git(checkout, "commit", "--allow-empty", "-qm", "Different revision")
    second = stage(checkout, git(checkout, "rev-parse", "HEAD"), tmp_path / "second", release())
    assert first != second
    assert first in (tmp_path / "first/Dockerfile").read_text()


@pytest.mark.parametrize("invalid", ["branch", "symlink"])
def test_unsafe_sources_leave_no_context(checkout: Path, tmp_path: Path, invalid: str) -> None:
    revision = "HEAD"
    if invalid == "symlink":
        module = checkout / "jira_mcp_server/main.py"
        module.unlink()
        module.symlink_to("../unrelated")
        git(checkout, "commit", "-qam", "Link")
        revision = git(checkout, "rev-parse", "HEAD")
    output = tmp_path / "context"
    with pytest.raises(ValueError):
        stage(checkout, revision, output, release())
    assert not output.exists()


def test_current_release_and_checksum_change_the_build(checkout: Path, tmp_path: Path) -> None:
    commit = git(checkout, "rev-parse", "HEAD")
    ids = {
        stage(checkout, commit, tmp_path / str(n), metadata)
        for n, metadata in enumerate((release(), release("9.8.8"), release("9.8.8", "b" * 64)))
    }
    assert len(ids) == 3


def test_reject_unverified_releases_before_writing(checkout: Path, tmp_path: Path) -> None:
    commit = git(checkout, "rev-parse", "HEAD")
    with pytest.raises(Blocked):
        stage(checkout, commit, tmp_path / "context", release(checksum="invalid"))
    assert not (tmp_path / "context").exists()


def test_missing_curl_explains_release_failure(checkout: Path, tmp_path: Path) -> None:
    commit = git(checkout, "rev-parse", "HEAD")
    output = tmp_path / "context"
    result = subprocess.run(
        [sys.executable, "-B", "-m", "tools.arm64_worker", checkout, commit, output],
        cwd=ROOT,
        env=dict(HOME=str(tmp_path), PATH=str(tmp_path)),
        text=True,
        capture_output=True,
        timeout=10,
    )
    assert result.returncode == 1 and not result.stdout
    assert "Codex" in result.stderr and "curl" in result.stderr
    assert "Traceback" not in result.stderr
    assert not output.exists()
