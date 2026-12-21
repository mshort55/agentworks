"""Opt-in native Codex probe for the same controlled implementation and publication."""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from acceptance.loopback import Reply, Request
    from agentworks.contracts import JsonObject
import json
import os
import shlex
import shutil
import sys
from pathlib import Path

from acceptance.loopback import run
from skill_inputs import role


def execute(args: list[str], task: JsonObject) -> None:
    # Keep the private service fixture outside the product, within Codex's sandbox.
    shared = Path.home()
    for name in ("mode", "jira.json"):
        shutil.copyfile(shared / name, name)
    Path("task.json").write_text(json.dumps(task))
    step = Path(__file__).resolve().with_name("bug_worker.py")

    def respond(request: Request) -> Reply:
        calls = [
            v for v in request["input"] if v["type"] == "function_call_output" and "output" in v
        ]
        if not calls:
            messages = [
                v["content"][0]["text"]
                for v in request["input"]
                if v.get("role") == "user" and v.get("type") == "message"
            ]
            required = "tdd" if task["stage"] == "implement" else role("architecture")
            body = (Path(os.environ["CODEX_HOME"]) / "skills" / required / "SKILL.md").read_text()
            assert any(body.strip() in message for message in messages), [s[:120] for s in messages]
            return "command", f'HOME="$PWD" python3 -B {shlex.quote(str(step))}'
        text = calls[-1]["output"]
        assert "Process exited with code 0" in text, text
        return "message", json.dumps(json.loads(text.split("Output:\n")[-1].splitlines()[-1]))

    try:
        # Map only the controlled image's interpreter and working directory to
        # their disposable equivalents. Keep registration required and read-only.
        # Native Codex initializes client-owned settings. Keep its per-session
        # home separate from the service double's immutable materialized files.
        private_home = Path(os.environ["CODEX_HOME"])
        pristine = private_home.with_name("materialized-" + task["execution"])
        private_home.rename(pristine)
        shutil.copytree(pristine, private_home)
        jira = shared / "jira"
        p = run(
            [
                os.environ["OFFLINE_CODEX"],
                "-c",
                f'mcp_servers.jira.command="{jira}/bin/python"',
                "-c",
                f'mcp_servers.jira.cwd="{jira}"',
                *args,
            ],
            respond,
            stdin=json.dumps(task),
        )
        private_home.rename(private_home.with_name("client-" + task["execution"]))
        pristine.rename(private_home)
        assert not p.returncode, p.stderr
    except Exception as exc:
        (shared / "probe-error").write_text(str(exc))
        raise
    with (shared / "events.jsonl").open("a") as log:
        log.write(Path("events.jsonl").read_text())
    Path("events.jsonl").unlink()
    assert Path("jira.json").read_bytes() == (shared / "jira.json").read_bytes()
    sys.exit()
