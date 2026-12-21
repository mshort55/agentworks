"""Controlled OpenShell readback and scripted Codex events for offline workers."""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from pathlib import Path

    from agentworks.contracts import JsonObject
import json
from hashlib import sha256

from skill_inputs import role


def registration(name: str = "jira") -> JsonObject:
    import tomllib
    from pathlib import Path

    entry = tomllib.loads(Path(".codex/config.toml").read_text())["mcp_servers"][name]
    transport = {key: entry[key] for key in ("command", "args", "cwd")}
    return dict(
        name=name,
        enabled=entry["enabled"],
        enabled_tools=entry["enabled_tools"],
        transport=dict(
            transport, type="stdio", env=entry.get("env"), env_vars=entry.get("env_vars", [])
        ),
    )


def projects(*keys: str) -> JsonObject:
    content = [dict(type="text", text=json.dumps(dict(key=k, name="sensitive"))) for k in keys]
    return dict(
        type="item.completed",
        item=dict(
            type="mcp_tool_call",
            status="completed",
            arguments={},
            server="jira",
            tool="get_projects",
            result=dict(content=content),
        ),
    )


def log_worker(home: Path, task: JsonObject, codex_home: Path) -> None:
    skills = codex_home / "skills"
    with (home / "workers").open("a") as log:
        names = sorted(p.parent.name for p in skills.glob("*/SKILL.md"))
        files = {
            str(p.relative_to(skills)): sha256(p.read_bytes()).hexdigest()
            for p in skills.rglob("*")
            if p.is_file() and ".system" not in p.parts
        }
        import tomllib

        enabled = tomllib.loads((skills.parent / "config.toml").read_text())["mcp_servers"]["jira"][
            "enabled_tools"
        ]
        log.write(
            json.dumps(
                dict(
                    skills=names,
                    files=files,
                    jira_tools=enabled,
                    release=task.get("release"),
                    matt=task.get("matt"),
                    stage=task["stage"],
                    jira_guidance=all(
                        text in task.get("goal", "")
                        for text in (role("issues"), "issue type", "template")
                    ),
                )
            )
            + "\n"
        )


def probe(task: JsonObject, failure: str = "") -> JsonObject:
    import shlex
    import subprocess

    for cmd in task["commands"]:
        p = subprocess.run(shlex.split(cmd), text=True, capture_output=True)
        item = dict(
            type="command_execution",
            status="completed",
            exit_code=p.returncode,
            command=shlex.join(["/bin/bash", "-c", cmd]),
            aggregated_output=p.stdout,
        )
        if failure in ("gh-network", "gh-expired"):
            item.update(
                exit_code=1,
                aggregated_output="network denied" if failure == "gh-network" else "HTTP 401",
            )
        print(json.dumps(dict(type="item.completed", item=item)))
    event = projects("LAB2") if failure == "denied-project" else projects("ENG", "UI", "LAB")
    if failure == "expired":
        event["item"].update(status="failed", error=dict(message="401 sensitive"))
    return event
