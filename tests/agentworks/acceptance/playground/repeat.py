"""Lose the terminal receipt twice and recover each through the installed skill."""

from __future__ import annotations

import base64
import json
import os
import shlex
import subprocess
from pathlib import Path
from typing import TYPE_CHECKING, cast

from ..records import ROOT, now, read, write
from .github import REPO, files

if TYPE_CHECKING:
    from agentworks.contracts import JsonObject
    from test_factory import FactoryFixture

    from ..records import Assessment, Observation, Shared


def history(f: FactoryFixture) -> JsonObject:
    return {
        key: {p.stem: read(p) for p in sorted(folder.glob(pattern))}
        for key, folder, pattern in [
            ("deliveries", f.checkout, "runs/*.json"),
            ("issues", f.home, "LAB-*.json"),
            ("prs", f.home, "draft*.json"),
        ]
    }


def run(shared: Shared) -> JsonObject:
    import guided_codex
    from test_factory import FactoryFixture

    f = FactoryFixture()
    shared["cleanup"] = f.doCleanups
    f.setUp()
    product = f.home / "product"
    product.mkdir()

    def git(*args: str) -> str:
        return subprocess.check_output(["git", *args], cwd=product, text=True).strip()

    git("init", "-q", "-b", "main")
    for name, value in files().items():
        (product / name).parent.mkdir(parents=True, exist_ok=True)
        (product / name).write_text(value)
    git("add", ".")
    git(
        "-c",
        "user.name=test",
        "-c",
        "user.email=test@example.invalid",
        "commit",
        "-qm",
        "Playground v1",
    )
    f.cli(*f.setup)
    f.root = f.home
    (f.home / "mode").touch()
    write(
        f.home / "tickets.json",
        [
            dict(
                id="unknown",
                title="[agentworks Playground] Unknown task",
                type="Task",
                outcome="Tasks.complete(9) returns (404, {}) for a missing task",
                target=REPO,
                push_target=REPO,
                push_remote="publish",
                pr="Return missing task",
                depends_on=[],
                required_checks=["python3 -B -m unittest test_tasks.TaskList.test_missing"],
            )
        ],
    )
    from ..staging import install

    install()
    (skill,) = Path(os.environ["CODEX_HOME"]).glob(
        "plugins/cache/*/*/*/skills/agentworks-automated/SKILL.md"
    )
    data: JsonObject = dict(
        real=[
            "Git",
            "agentworks CLI",
            subprocess.check_output(["codex", "--version"], text=True).strip(),
        ],
        simulated=[
            "GitHub",
            "Actions",
            "Jira MCP",
            "OpenShell",
            "CI",
            "worker and model responses",
        ],
        initial=history(f),
        input=(f.home / "tickets.json").read_text(),
        start=git("rev-parse", "HEAD"),
        calls=[],
        fixture="Playground v1",
    )
    for number, run_id in enumerate(("first", "second"), 10):
        base = "acceptance/" + run_id
        git("branch", base, data["start"])
        (f.home / "sequence").write_text(str(number))
        (f.home / "lost-receipt").touch()
        args = [
            "submit",
            "--file",
            "tickets.json",
            "--plan",
            "tickets.json",
            "--yes",
            "--target",
            REPO,
            "--playground-run",
            run_id,
            "--scenario",
            "automated-api",
            "--base",
            base,
        ]
        first: JsonObject = dict(
            at=now(), args=args, before=history(f), base=git("rev-parse", base)
        )
        first["lost"] = f.cli(*args, success=False).strip()
        first["accepted"] = history(f)
        command = (
            'export HOME="$PWD" PYTHONDONTWRITEBYTECODE=1 '
            'PATH="$PWD:'
            + str(ROOT / "bin")
            + ':/usr/bin:/bin"; '
            + shlex.join(["agentworks", *args])
        )
        name = guided_codex.PLUGIN + ":agentworks-automated"
        (link,) = guided_codex.invoke(f, skill, name, "Recover " + shlex.join(args), [command])
        first.update(
            skill=name,
            tool=command.replace(str(ROOT), "$CHECKOUT"),
            transcript=link.strip(),
            terminal=f.cli(*args).strip(),
            after=history(f),
            end=now(),
        )
        first["request"] = read(f.checkout / "requests" / first["terminal"].split("/")[-1])
        data["calls"].append(first)
    data["events"] = [
        json.loads(line) for line in (f.home / "events.jsonl").read_text().splitlines()
    ]
    return data


def review(data: Observation) -> Assessment:
    data = cast("JsonObject", data)
    retry = "Run bin/verify-agentworks run --check interaction.repeat-run"
    previous = data["initial"]
    if any(previous.values()) or len(data["calls"]) != 2:
        return "missing", "Require empty services and two approval histories", retry
    for n, call in enumerate(data["calls"], 1):
        current = call["after"]
        if (
            previous != call["before"]
            or current != call["accepted"]
            or any(
                len(rows) != n or any(rows.get(key) != v for key, v in previous[k].items())
                for k, rows in current.items()
            )
        ):
            return "failed", "Duplicate, missing or changed earlier service work", retry
        name = ("first", "second")[n - 1]
        scope = dict(run=name, base="acceptance/" + name, scenario="automated-api")
        selection = dict(
            playground=scope,
            targets=[REPO],
            plans=["tickets.json"],
            files={"tickets.json": base64.b64encode(data["input"].encode()).decode()},
        )
        (key,) = set(current["issues"]) - set(previous["issues"])
        issue = current["issues"][key]
        (draft,) = set(current["prs"]) - set(previous["prs"])
        pr = current["prs"][draft]
        (run_id,) = set(current["deliveries"]) - set(previous["deliveries"])
        record = current["deliveries"][run_id]
        if (
            record["url"] != call["terminal"]
            or call["transcript"] != call["terminal"]
            or "HTTP 503" not in call["lost"]
            or run_id not in call["lost"]
            or call["skill"] != "agentworks:agentworks-automated"
            or shlex.join(["agentworks", *call["args"]]) not in call["tool"]
            or call["request"]["selection"] != selection
            or record["playground"] != scope
            or record["run"] != run_id
            or call["base"] != data["start"]
            or record["implementation"]["start"] != data["start"]
        ):
            return "failed", "Different input, receipt, assignment or base", retry
        if (
            issue["reference"] != record["reference"]
            or issue["playground"] != scope
            or issue["reference"] in [row["reference"] for row in previous["issues"].values()]
            or not issue["title"].startswith("[agentworks Playground] ")
            or issue["project"] != "LAB"
            or issue["label"] != "agentworks-playground"
            or issue["links"] != [pr["pr"]]
            or pr["pr"] in [row["pr"] for row in previous["prs"].values()]
            or pr["key"] != key
            or record["issue"]["key"] != key
            or pr["destination"] != REPO
            or pr["push_target"] != REPO
            or pr["base"] != scope["base"]
            or pr["branch"] != f"change/{name}/automated-api"
            or record["draft"]["pr"] != pr["pr"]
        ):
            return "failed", "Wrong or reused LAB issue, branch or PR", retry
        if not record["verification"]["tested"] == record["review"]["reviewed"] == pr["head"]:
            return "stale", "Draft changed since verification", retry
        previous = current
    for operation in ("create", "draft", "link"):
        if sum(event["operation"] == operation for event in data["events"]) != 2:
            return "failed", "Unexpected operation count for " + operation, retry
    return "passed", "Two independent deliveries with one issue and one draft each", ""
