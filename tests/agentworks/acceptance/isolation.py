"""Give each group private files, settings, process environment and loopback."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path
from typing import TYPE_CHECKING, TextIO

from . import staging
from .records import ROOT

if TYPE_CHECKING:
    from tools.organization import Verified


def workspace(root: Path, assignment: str) -> Path:
    # Never accept deletion paths from saved observations.
    return Path("/tmp") / f"verify-agentworks-{os.getuid()}-{root.name}-{assignment}"


def reclaim(root: Path, assignment: str) -> None:
    work = workspace(root, assignment)
    if work.is_dir() and not work.is_symlink() and work.stat().st_uid == os.getuid():
        marker = work / ".owner"
        if marker.is_file() and not marker.is_symlink() and marker.read_text() == str(root):
            shutil.rmtree(work)


def launch(
    root: Path, assignment: str, path: Path, lock: TextIO, candidate: str, verified: Verified | None
) -> int:
    folder = workspace(root, assignment)
    folder.mkdir(mode=0o700)
    (folder / ".owner").write_text(str(root))
    env = prepare(folder, candidate, verified)
    if env is None:
        return 1
    codex = shutil.which("codex")
    if codex:
        (folder / "bin/codex").symlink_to(Path(codex).resolve())
    # Hold the same open file description across a lead interruption.
    return subprocess.run(
        ["unshare", "-nr", sys.executable, "-B", "-m", "acceptance.worker", path],
        cwd=folder / "repo/tests/agentworks",
        env=env,
        pass_fds=(lock.fileno(),),
        capture_output=True,
    ).returncode


def prepare(folder: Path, candidate: str, verified: Verified | None) -> dict[str, str] | None:
    """Stage one pinned checkout and return its private process environment."""
    for name in ("home/.codex", "tmp", "bin", "repo"):
        (folder / name).mkdir(parents=True)
    repo = folder / "repo"
    # Resolve the same commit for every group even if HEAD or the working tree moves.
    index = dict(
        HOME=str(folder / "home"),
        PATH="/usr/bin:/bin",
        GIT_CONFIG_NOSYSTEM="1",
        GIT_INDEX_FILE=str(folder / "index"),
        GIT_NO_LAZY_FETCH="1",
        GIT_NO_REPLACE_OBJECTS="1",
        GIT_ALLOW_PROTOCOL="file",
    )
    for command in (["read-tree", candidate], ["checkout-index", "--all", f"--prefix={repo}/"]):
        if subprocess.run(["git", *command], cwd=ROOT, env=index, capture_output=True).returncode:
            return None
    staging.prepare(repo, verified)
    # No inherited client configuration.
    return dict(
        HOME=str(folder / "home"),
        CODEX_HOME=str(folder / "home/.codex"),
        TMPDIR=str(folder / "tmp"),
        LANG="C.UTF-8",
        GIT_CONFIG_NOSYSTEM="1",
        GIT_ALLOW_PROTOCOL="file",
        PYTHONDONTWRITEBYTECODE="1",
        PATH=f"{folder}/bin:{Path(sys.executable).parent}:/usr/bin:/bin:/usr/local/bin",
    )
