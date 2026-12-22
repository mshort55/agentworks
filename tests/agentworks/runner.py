"""Controlled GitHub Actions contexts for isolated delivery scenarios."""

from __future__ import annotations

import json
import os
from collections.abc import Mapping
from hashlib import sha256
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from unittest import TestCase


def serve(test: TestCase, home: Path) -> None:
    if "OFFLINE_CODEX" in os.environ:
        import jira_fixture
        from acceptance.loopback import enable_loopback

        enable_loopback()
        jira_fixture.start(test, home)


def job(env: Mapping[str, str], event: str = "push") -> dict[str, str]:
    home = Path(env["HOME"])
    keys = {
        "PYTHONPATH",
        "CLOCK",
        "OFFLINE_CODEX",
        "GIT_CONFIG_NOSYSTEM",
        "GIT_ALLOW_PROTOCOL",
        "LANG",
        "TMPDIR",
    }
    if env.get("CLOCK") or env.get("OFFLINE_CODEX"):
        (home / "worker.env").write_text(json.dumps({key: env[key] for key in keys if key in env}))
    path = (
        ".github/workflows/agentworks"
        + {"schedule": "-watch", "workflow_run": "-recover"}.get(event, "")
        + ".yml"
    )
    keys.update({"HOME", "PATH", "PYTHONDONTWRITEBYTECODE"})
    env = {key: env[key] for key in keys if key in env}
    installation = json.loads((home / ".config/agentworks/installation-11.json").read_bytes())
    return dict(
        env,
        **access(event),
        AGENTWORKS_RELEASE_SHA256=installation["release"],
        AGENTWORKS_CLI_SHA256=sha256((home / "openshell").read_bytes()).hexdigest(),
        AGENTWORKS_CLI_IMAGE_DIGEST="sha256:" + "b" * 64,
        GITHUB_REPOSITORY="dev/agentworks-actions",
        GITHUB_ACTOR="dev",
        GITHUB_TRIGGERING_ACTOR="dev",
        GITHUB_SHA="f" * 40,
        GITHUB_REF="refs/heads/main",
        GITHUB_RUN_ID="12",
        GITHUB_RUN_ATTEMPT="1",
        GITHUB_EVENT_NAME=event,
        RUNNER_ENVIRONMENT="github-hosted",
        APPROVED_SCHEDULE="*/15 * * * *",
        GITHUB_WORKFLOW_REF=f"dev/agentworks-actions/{path}@refs/heads/main",
        AGENTWORKS_WORKER_CLIENT_SECRET="sensitive-worker",
    )


def access(event: str) -> dict[str, str]:
    return dict(
        AGENTWORKS_AUDIT_TOKEN="read-only",
        GH_TOKEN="job",
        RUNNER_NAME="GitHub Actions 1",
        GITHUB_JOB="recover" if event == "workflow_run" else "coordinate",
    )


def running(job: Mapping[str, object], fault: str) -> dict[str, object]:
    entry = dict(
        run_id=job["id"],
        run_attempt=job["run_attempt"],
        head_sha=job["head_sha"],
        name=os.environ["GITHUB_JOB"],
        status="completed" if fault == "job-stopped" else "in_progress",
        labels=["self-hosted"] if fault == "job-runner" else ["ubuntu-24.04"],
        runner_name="GitHub Actions 1",
    )
    jobs = [entry] * (2 if fault == "job-duplicate" else 1)
    return dict(total_count=len(jobs), jobs=jobs)


def launch(
    source: str,
    command: str,
    directory: Path,
    env: Mapping[str, str],
    *,
    timeout: float | None = None,
) -> None:
    """Check the installed bootstrap step and preserve the controlled test clock."""
    import shlex
    import subprocess

    step = next(
        line.split("run: ")[1] for line in source.splitlines() if "sha256sum --check" in line
    )
    subprocess.run(
        ["bash", "-c", step],
        env={"PATH": "/usr/bin:/bin"},
        cwd=directory,
        check=True,
        stdout=subprocess.DEVNULL,
    )
    args = shlex.split(command)
    if "CLOCK" in env:
        args[-1:] = [
            "-c",
            "import runpy, time, os; time.time=lambda: float(os.environ['CLOCK']); runpy.run_path('bootstrap.py')",
        ]
    subprocess.run(args, cwd=directory, env=env, check=True, timeout=timeout)
