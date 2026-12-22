"""Local onboarding and delivery previews with scripted decisions."""

import hashlib
import json
import subprocess
import sys
from pathlib import Path

from tests.test_entries import SETUP, snapshot
from tools import ROOT


def test_apply_only_the_approved_combined_preview(tmp_path: Path) -> None:
    repo = tmp_path / "source"
    env = {"HOME": str(tmp_path), "GIT_CONFIG_NOSYSTEM": "1"}
    subprocess.run(["git", "init", "--template=", "-q", repo], env=env, check=True)
    onboard(repo, SETUP / "interview.py", env)


def onboard(repo: Path, helper: Path, env: dict[str, str]) -> None:
    def interview(**facts: object) -> str:
        return subprocess.check_output(
            [sys.executable, "-ISB", helper],
            input=json.dumps(facts),
            text=True,
            cwd=repo,
            env=env,
            timeout=5,
        )

    (repo / "AGENTS.md").write_text("Team rules\n")
    (repo / "CLAUDE.md").write_text("Personal rules\n")
    before = snapshot(repo)
    changes = {
        "AGENTS.md": ["Team rules\n", "Team rules\nSee [guide](docs/team.md).\n"],
        "docs/team.md": ["", "Test with make check.\n"],
    }
    known = [
        "build",
        "lint",
        "test",
        "review",
        "tracker",
        "triage",
        "domain",
        "project",
        "components",
    ]
    proposal = dict(known=known, changes=changes | {"CLAUDE.md": ["Personal rules\n", "Other\n"]})
    preview = interview(**proposal)
    assert all(name in preview for name in (*changes, "CLAUDE.md"))
    assert "No edits approved" in interview(**proposal, approved_preview="")
    assert snapshot(repo) == before

    # The participant drops the declined client edit and requests fresh approval.
    proposal["changes"] = changes
    assert "No edits approved" in interview(**proposal, approved_preview=preview)
    approved = interview(**proposal)
    assert "Preview matches" in interview(**proposal, approved_preview=approved)
    assert snapshot(repo) == before
    subprocess.run(["git", "apply"], cwd=repo, env=env, input=approved, text=True, check=True)
    assert snapshot(repo) == before | {
        "AGENTS.md": b"Team rules\nSee [guide](docs/team.md).\n",
        "docs/team.md": b"Test with make check.\n",
    }


def test_review_exact_inputs_before_automated_delivery(tmp_path: Path) -> None:
    plan = b"PR 1 team/api\nPR 2 team/docs after PR 1\n"
    spec = b"Document the API.\r\n"
    (tmp_path / "plan.md").write_bytes(plan)
    (tmp_path / "spec.md").write_bytes(spec)
    (tmp_path / "notes.md").write_text("Do not select.")
    gh = tmp_path / "gh"
    gh.write_text("#!/bin/sh\necho called >> calls\nexit 1\n")
    gh.chmod(0o700)
    before = snapshot(tmp_path)
    result = subprocess.run(
        [
            sys.executable,
            "-ISB",
            ROOT / "bin/agentworks",
            "submit",
            "--file",
            "plan.md",
            "--file",
            "spec.md",
            "--plan",
            "plan.md",
            "--target",
            "team/api",
            "--target",
            "team/docs",
        ],
        cwd=tmp_path,
        env={"HOME": str(tmp_path), "PATH": str(tmp_path)},
        input="n\n",
        text=True,
        capture_output=True,
        timeout=5,
    )
    assert result.returncode == 1 and "Submission cancelled" in result.stderr
    assert snapshot(tmp_path) == before
    summary = json.loads(result.stdout.split("Approve these files")[0])
    assert summary["targets"] == ["team/api", "team/docs"]
    assert summary["plans"] == ["plan.md"]
    assert summary["files"] == ["plan.md", "spec.md"]
    assert summary["sha256"] == {
        "plan.md": hashlib.sha256(plan).hexdigest(),
        "spec.md": hashlib.sha256(spec).hexdigest(),
    }
    assert "Document the API" not in result.stdout
