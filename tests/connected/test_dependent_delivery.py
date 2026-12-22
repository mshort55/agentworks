"""Disposable local Git merges through real coordinator and worker processes."""

import json
import subprocess
import sys
import time
from pathlib import Path

import pytest
from agentworks.contracts import JsonObject

from tests.connected.test_local import checkout, local
from tests.connected.test_local_progress import wait_for
from tests.connected.test_local_run import client, paused
from tools.local import Environment
from tools.local_run import Store


@pytest.fixture
def delivery(tmp_path: Path) -> tuple[Path, str]:
    repo = checkout(tmp_path / "checkout")
    path = Path(paused(repo)["source"]) / "tickets.json"
    [item] = json.loads(path.read_text())
    tickets = [dict(item, id=name, pr=name) for name in ("api", "data", "ui")]
    tickets[-1]["depends_on"] = ["merge:api", "merge:data"]
    path.write_text(json.dumps(tickets))
    run = client(repo, "preview")["digest"]
    client(repo, "submit", "--approve", run)
    local(repo, "progress")
    return repo, run


def ui_counts(view: JsonObject) -> tuple[int, int, int]:
    progress = [event["kind"] for event in view["progress"] if event.get("ticket") == "ui"]
    observed = [event["kind"] for event in view["observations"] if event.get("ticket") == "ui"]
    return progress.count("claim"), progress.count("dispatch"), observed.count("start")


@pytest.mark.parametrize("order", [("api", "data"), ("data", "api")])
def test_unattended_release(delivery: tuple[Path, str], order: tuple[str, str]) -> None:
    repo, run = delivery
    store = Store(Environment(repo).database)
    first, last = order
    client(repo, "merge", run, first)
    store.observe(run, dict(kind="merge-notification", ticket=last, merge="f" * 40))
    local(repo, "progress")
    before = client(repo, "inspect", run)
    assert ui_counts(before) == (0, 0, 0)
    assert last in before["blocker"] and "merge" in before["next_action"]
    try:
        local(repo, "resume")
        merge = client(repo, "merge", run, last)
        wait_for(repo, run, "accepted", "ui")
        assert client(repo, "merge", run, last) == merge
        local(repo, "progress")
        final = client(repo, "inspect", run)
        assert ui_counts(final) == (1, 1, 1)
        assert sum(e["kind"] == "merge-notification" for e in final["observations"]) == 4
    finally:
        local(repo, "remove")


@pytest.mark.parametrize("change", ["stop", "remove-merge", "revoke"])
def test_release_before_claim(delivery: tuple[Path, str], change: str) -> None:
    repo, run = delivery
    env = Environment(repo)
    store = Store(env.database)
    first = client(repo, "merge", run, "data")
    client(repo, "merge", run, "api")
    gate = env.root / "hold-claims"
    gate.mkdir()
    with subprocess.Popen(
        [sys.executable, "-ISB", repo / "bin/agentworks", "local", "progress"],
        stdout=subprocess.PIPE,
        env={},
    ) as coordinator:
        try:
            deadline = time.monotonic() + 5
            while not any(path.read_text().startswith("ui ") for path in gate.iterdir()):
                assert time.monotonic() < deadline
                time.sleep(0.01)
            released = store.inspect(run)
            assert released["progress"][-1]["kind"] == "release"
            assert ui_counts(released) == (0, 0, 0)
            if change == "stop":
                coordinator.kill()
                assert coordinator.wait(timeout=5) < 0
            elif change == "remove-merge":
                subprocess.run(
                    ["git", "update-ref", "-d", first["ref"], first["merge"]],
                    cwd=env.remote,
                    env=env.env,
                    check=True,
                    timeout=5,
                )
            else:
                store.observe(run, dict(kind="revoked"))
        finally:
            gate.rename(env.root / "released")
        if change != "stop":
            assert coordinator.wait(timeout=5) == 1
            view = client(repo, "inspect", run)
            assert ui_counts(view) == (0, 0, 0)
            assert ("revoked" if change == "revoke" else "prerequisite") in view["blocker"].lower()
            assert "inspect" in view["next_action"].lower()
            return
    try:
        local(repo, "resume")
        finished = wait_for(repo, run, "accepted", "ui")
        assert ui_counts(finished) == (1, 1, 1)
        assert finished["request"] == released["request"]
        assert sum(e["kind"] == "merge-notification" for e in finished["observations"]) == 2
    finally:
        local(repo, "remove")
