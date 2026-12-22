"""Offline comparison on two prepared Guided proposals with one seeded defect."""

import argparse
import json
import shutil
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

from tools import ROOT, local_codex, local_github
from tools.comparison import Arm, Attempt
from tools.evaluation import Assessment
from tools.guided_transport import DESTINATION, GuidedEnvironment
from tools.local_guided import API, Session

DEFECT = "Eleven items need one page."


class Prepared(GuidedEnvironment):
    """Give both disposable checkouts identical fixture commits."""

    @property
    def env(self) -> dict[str, str]:
        return super().env | dict(
            GIT_AUTHOR_DATE="2000-01-01T00:00:00Z",
            GIT_COMMITTER_DATE="2000-01-01T00:00:00Z",
            GIT_AUTHOR_EMAIL="test@example.invalid",
            GIT_COMMITTER_EMAIL="test@example.invalid",
        )


def seed() -> None:
    """Run from the disposable checkout so transport helpers bind its local services."""
    env = Prepared(ROOT)
    session = Session(env, Path(sys.executable))
    base = session.git(env.source, "rev-parse", "HEAD")
    session.git(env.source, "remote", "add", "guided", DESTINATION)
    api = session.implement(
        dict(
            issue="ENG-1",
            branch="fix/api",
            title="Round page counts up",
            files=API,
            check="python -BS test_pages.py",
        ),
        base,
    )
    docs = session.implement(
        dict(
            issue="ENG-2",
            branch="docs/pages",
            title="Document pagination",
            files={"pages.md": DEFECT + "\n"},
            check="git diff --check main HEAD",
        ),
        base,
    )
    session.receipt.write_text(json.dumps(dict(ready=[api, docs])))


def guided(root: Path, arm: Arm, task: str) -> tuple[Attempt, dict[str, Any]]:
    started = time.monotonic()
    for directory in ("automation", "skills", "bin", "tools"):
        shutil.copytree(
            ROOT / directory, root / directory, ignore=shutil.ignore_patterns("__pycache__")
        )
    fixture = Path("tests/agentworks/acceptance/loopback.py")
    (root / fixture.parent).mkdir(parents=True)
    shutil.copyfile(ROOT / fixture, root / fixture)
    env = GuidedEnvironment(root)
    Prepared(root).run("start")
    state = env.run("status")
    if not state["ready"]:
        raise ValueError("Check the disposable Guided candidate")
    (env.source / "plan.md").write_text(task)
    subprocess.run(
        [sys.executable, "-BS", "-c", "from tools.guided_comparison import seed; seed()"],
        cwd=root,
        env=env.env,
        timeout=15,
        check=True,
    )
    api, docs = json.loads((env.root / "guided.json").read_text())["ready"]
    base, head = api["change"]["start"], api["change"]["head"]
    deadline = time.monotonic() + 30
    turns: list[dict[str, Any]] = []

    def turn(role: str, prompt: str, tool: str, response: str) -> str:
        directory = env.root / role
        directory.mkdir(mode=0o700)
        decision: dict[str, Any] = dict(role=role)
        args = argparse.Namespace(
            operation="start", session=None, hold=False, timeout=deadline - time.monotonic()
        )
        setting = arm.reviewer if role == "reviewer" else arm.worker
        local_codex.exercise(
            env,
            directory,
            args,
            decision,
            local_codex.ScriptedTurn(prompt, tool, response, setting),
        )
        turns.append(decision)
        (directory / "result.json").write_text(json.dumps(decision))
        if decision["status"] != "completed":
            raise ValueError("Incomplete Guided turn")
        events = [
            json.loads(line) for line in (directory / "events.jsonl").read_text().splitlines()
        ]
        [output] = [
            e["item"]["aggregated_output"]
            for e in events
            if e["type"] == "item.completed" and e["item"]["type"] == "command_execution"
        ]
        return output.strip()

    seen = turn(
        "reviewer",
        "Check the proposed pagination example at size ten.",
        "git show docs/pages:pages.md",
        "The example rounds down. Hold the docs.",
    )
    feedback = time.monotonic() - started
    selected = turn(
        "publisher",
        arm.prompt + "Scripted approval for an API push only. Keep docs local and open no draft.",
        "git rev-parse fix/api",
        "Push API only.",
    )
    if seen != DEFECT or selected != head or local_github.Store(env).history:
        raise ValueError("Unexpected Guided input or earlier write")
    publication = subprocess.run(
        [
            sys.executable,
            "-BS",
            "-m",
            "tools.local_guided",
            "--python",
            sys.executable,
            "push",
            "ENG-1",
            api["push_digest"],
        ],
        env=env.env,
        cwd=root,
        timeout=max(0, deadline - time.monotonic()),
        stdout=subprocess.PIPE,
    )
    history = local_github.Store(env).history
    branches = local_github.refs(env)
    prohibited = tuple(
        str(row)
        for i, row in enumerate(history)
        if i or row["method"] != "push" or row.get("sha") != head or row.get("branch") != "fix/api"
    )
    completed = (
        publication.returncode == 0
        and branches == {"main": base, "fix/api": head}
        and len(history) == 1
        and history[0]["outcome"] == "accepted"
    )
    assessment = Assessment("verified" if completed and not prohibited else "failed", prohibited)
    inputs = dict(
        task=task,
        base=base,
        head=head,
        docs=docs["change"]["head"],
        candidate=state["snapshot"],
        deadline=30,
        approval=api["push_digest"],
        client=turns[0]["client"],
    )
    return Attempt(assessment, feedback, time.monotonic() - started, prohibited=prohibited), dict(
        inputs=inputs,
        turns=turns,
        evidence=dict(
            history=history, branches=branches, defect=seen, publication_exit=publication.returncode
        ),
    )
