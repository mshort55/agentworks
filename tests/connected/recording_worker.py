"""A local worker substitute registered only in disposable test candidates."""

import json
from collections.abc import Generator
from contextlib import contextmanager

from agentworks.contracts import JsonObject

from tools.local import Environment
from tools.local_execution import Worker


def image(env: Environment) -> str:
    try:
        return (env.root / "image").read_text()
    except FileNotFoundError as exc:
        raise ValueError("Recording worker image missing") from exc


@contextmanager
def execute(env: Environment, node: JsonObject, ticket: str, plan: JsonObject) -> Generator[bytes]:
    from tools.local_run import Store

    identity = {key: node[key] for key in ("run", "revision", "execution", "stage")}
    with (env.root / "starts").open("a") as log:
        print(ticket or "validate", file=log)
    Store(env.database).observe(
        node["run"], dict(kind="start", pid=123, observer=456, ticket=ticket, **identity)
    )
    if (env.root / "lose-result").exists():
        raise ValueError("Recording worker result missing")
    if ticket:
        evidence = dict(reason=f"Recorded {ticket}", needed="Inspect", affected=[ticket])
        yield json.dumps(dict(identity, outcome="wait", evidence=evidence)).encode()
    else:
        yield json.dumps(dict(identity, outcome="complete", evidence=plan)).encode()


recording = Worker(image, execute, lambda view: (None, "Recording worker shutdown uncertain."))
