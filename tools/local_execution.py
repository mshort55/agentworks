"""Local workers own process execution and the evidence of validation shutdown."""

import json
import subprocess
import sys
import time
from collections.abc import Callable, Generator
from contextlib import AbstractContextManager, contextmanager
from dataclasses import dataclass
from functools import partial
from typing import TypedDict

from agentworks.contracts import JsonObject

from tools import local_openshell, local_recovery
from tools.local import Environment


class WorkerPin(TypedDict):
    name: str
    inputs: str


@dataclass(frozen=True)
class Worker:
    inputs: Callable[[Environment], str]
    execute: Callable[[Environment, JsonObject, str, JsonObject], AbstractContextManager[bytes]]
    shutdown: Callable[[JsonObject], tuple[JsonObject | None, str]]
    scripted_clients: bool = False
    openshell: bool = False


class ScriptedWorkerStopped(ValueError):
    def __init__(self, stage: str) -> None:
        super().__init__(f"Scripted UI {stage} worker stopped without a result.")
        self.action = {
            "implement": "Inspect worker activity, local commits and Jira history.",
            "verify": "Inspect worker activity and the tested commit.",
            "draft": "Inspect worker activity, GitHub pushes and drafts, and Jira link history.",
            "review": "Inspect worker activity, GitHub reviews and the linked Jira issue.",
        }[stage]


@contextmanager
def execute(
    env: Environment, node: JsonObject, ticket: str, plan: JsonObject, *, openshell: bool = False
) -> Generator[bytes]:
    identity = {key: node[key] for key in ("run", "revision", "execution", "stage")}
    task = dict(
        openshell=openshell,
        worktree=str(env.worktree),
        database=str(env.database),
        automation=str(env.candidate / "automation"),
        identity=identity,
        ticket=ticket,
        plan=plan,
        lease=env.lease,
    )
    if ticket == "ui" and env.scripted:
        task.update(clients=env.scripted)
    script = "local_worker.py" if ticket else "local_supervisor.py"
    with subprocess.Popen(
        [sys.executable, "-ISB", env.candidate / "tools" / script],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        env=env.env,
        cwd=env.source,
        pass_fds=(env.lease,),
    ) as child:
        if not ticket:
            assert child.stdin and child.stdout
            child.stdin.write(json.dumps(task).encode() + b"\n")
            child.stdin.flush()
            raw = child.stdout.readline()
            if not raw.strip():
                raise ValueError("Validation result missing. Check shutdown evidence.")
            hold(env, "result")
            yield raw
            return
        raw, _ = child.communicate(json.dumps(task).encode())
    from tools.local_run import Store

    Store(env.database).observe(
        node["run"],
        dict(kind="exit", pid=child.pid, ticket=ticket, code=child.returncode, **identity),
    )
    if child.returncode:
        if openshell:
            raise ValueError("OpenShell worker stopped. Inspect sandbox and service history.")
        if ticket == "ui" and env.scripted:
            raise ScriptedWorkerStopped(identity["stage"])
        raise ValueError("Synthetic worker stopped without a result")
    yield raw


def hold(env: Environment, point: str) -> None:
    """Bounded timing controls for interrupting a synthetic validation."""
    deadline = time.monotonic() + 10
    while (env.root / f"hold-{point}").exists():
        if time.monotonic() >= deadline:
            raise ValueError(f"Release hold-{point}")
        time.sleep(0.01)


# Only trusted candidate code registers workers. Requests never specify executable paths.
WORKERS = {
    "openshell": Worker(
        local_openshell.inputs,
        partial(execute, openshell=True),
        local_openshell.shutdown,
        openshell=True,
    ),
    "reduced": Worker(lambda env: "host", execute, local_recovery.shutdown, scripted_clients=True),
}


def resolve(name: object) -> Worker:
    if not isinstance(name, str) or name not in WORKERS:
        raise ValueError("Selected local worker unavailable. Inspect the candidate.")
    return WORKERS[name]


def pin(env: Environment, name: str) -> WorkerPin:
    return WorkerPin(name=name, inputs=resolve(name).inputs(env))


def selected(request: JsonObject) -> Worker | None:
    """A saved request may outlive the candidate that supplied its worker."""
    return WORKERS.get(request["selection"]["worker"]["name"])


def scripted_ui(request: JsonObject, ticket: str) -> bool:
    selection = request["selection"]
    return (
        ticket == "ui"
        and selection.get("tickets") == "delivery.json"
        and (worker := selected(request)) is not None
        and worker.scripted_clients
    )


def shutdown(view: JsonObject) -> tuple[JsonObject | None, str]:
    try:
        worker = resolve(view["request"]["selection"]["worker"]["name"])
    except (KeyError, TypeError, ValueError):
        return None, "Selected worker unavailable. Shutdown uncertain."
    return worker.shutdown(view)
