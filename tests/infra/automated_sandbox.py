"""Explicit exercise on a disposable, provider-free OpenShell gateway with local clients."""

import json
import resource
import shutil
import subprocess
import sys
import time
from pathlib import Path

from agentworks.contracts import JsonObject

from tests.connected.test_local import checkout, local
from tests.connected.test_local_recovery import progress
from tests.connected.test_local_run import client
from tests.infra.automated_offline import prepare, submitted, verify_delivery
from tests.infra.test_local_guided import git, jira_writes, run
from tools.local import Environment
from tools.local_run import Store

SELECTION = ["--worker", "openshell", "--tickets", "delivery.json"]


def interrupt(env: Environment, digest: str) -> None:
    """Kill after the worker exits but before acceptance. Only the supervisor can attest shutdown."""
    hold = env.root / "hold-result"
    hold.touch()
    store = Store(env.database)
    deadline = time.monotonic() + 300
    with progress(env) as coordinator:
        try:
            while True:
                before = store.inspect(digest)
                if any(e["kind"] == "exit" for e in before["observations"]):
                    break
                assert coordinator.poll() is None and time.monotonic() < deadline, before
                time.sleep(0.1)
            assert [e["kind"] for e in before["observations"]] == [
                "notification",
                "start",
                "sandbox",
                "retired",
                "exit",
            ]
            assert {e["execution"] for e in before["observations"]} == {
                before["receipt"]["execution"]
            }
            assert before["observations"][-1]["code"] == 0
            local(env.worktree, "progress")
            assert store.inspect(digest) == before
        finally:
            coordinator.kill()
            assert coordinator.wait(timeout=5) == -9
            hold.unlink()
    deadline = time.monotonic() + 5
    while not any(e["kind"] == "shutdown" for e in store.inspect(digest)["progress"]):
        assert time.monotonic() < deadline
        time.sleep(0.01)
    ready = client(env.worktree, "inspect", digest)
    assert "progress" in ready["next_action"]
    assert ready["receipt"]["execution"] == before["receipt"]["execution"]


def verify_workers(env: Environment, saved: JsonObject, interrupted: bool) -> None:
    events = saved["observations"]
    boxes = [e for e in events if e["kind"] == "sandbox"]
    assert [e["role"] for e in boxes] == ["validate"] * (1 + int(interrupted)) + [
        "api",
        "data",
        "implement",
        "verify",
        "draft",
        "publisher",
        "review",
    ]
    assert len({e["sandbox"] for e in boxes}) == len(boxes)
    assert [e["execution"] for e in boxes if e["role"] != "publisher"] == [
        e["execution"] for e in events if e["kind"] == "start"
    ]
    assert len([e for e in events if e["kind"] == "retired"]) == len(boxes)
    workers: set[str] = set()
    for box in boxes:
        assert dict(box, kind="retired") in events
        log = env.root / "sandboxes" / box["name"] / "events.jsonl"
        observed = [json.loads(line) for line in log.read_text().splitlines()]
        assert {e["id"] for e in observed} == {box["sandbox"]}
        assert observed[0]["event"] == "created" and observed[-1]["event"] == "absent"
        active = [e for e in observed if e["event"] == "verified"]
        assert active and all(e["providers"] == [] for e in active)
        assert all(e["containers"]["sandbox"]["network"] == "none" for e in active)
        workers.add(active[0]["containers"]["sandbox"]["id"])
    assert len(workers) == len(boxes)
    [transfer] = [e for e in events if e["kind"] == "transfer"]
    assert transfer["source"] == boxes[-3]["sandbox"]
    assert transfer["publisher"] == boxes[-2]["sandbox"]
    assert transfer["tested"] == git(env, env.remote, "rev-parse", "fix/pages")
    assert transfer["tree"] == git(env, env.remote, "rev-parse", "fix/pages^{tree}")


def exercise(root: Path, settings: JsonObject, interrupted: bool) -> None:
    start = time.monotonic()

    def mark(phase: str) -> None:
        print(json.dumps(dict(phase=phase, elapsed_s=time.monotonic() - start)), flush=True)

    repo = checkout(root / "candidate")
    env = Environment(repo)
    mark("checkout")
    cold = local(repo, "start")
    (root / "start.json").write_text(json.dumps(cold, indent=2))
    mark("reduced cold start")
    assert cold["mode"] == "reduced" and cold["ready"]
    assert local(repo, "start") == cold
    mark("reduced warm start")
    local(repo, "pause")
    (env.root / "openshell.json").write_text(json.dumps(settings))
    reduced = prepare(env)
    preview = client(repo, "preview", *SELECTION)
    digest = preview["digest"]
    assert reduced != digest and preview["substitutions"]
    print(json.dumps(preview), flush=True)
    mark("approved scope visible")
    drop = subprocess.run(
        [
            sys.executable,
            "-ISB",
            repo / "bin/agentworks",
            "local",
            "submit",
            *SELECTION,
            "--approve",
            digest,
            "--disconnect",
        ],
        capture_output=True,
        env={},
        timeout=5,
    )
    assert drop.returncode and b"Disconnected after saving" in drop.stderr
    original = client(repo, "inspect", digest)
    assert original["request"]["selection"]["worker"] == preview["worker"]
    assert client(repo, "submit", *SELECTION)["link"] == original["link"]
    assert client(repo, "inspect", original["link"]) == original
    assert not original["observations"] and "paused" in original["blocker"]
    mark("saved run recovered")
    neighbor, other = submitted(root / "neighbor")
    untouched = client(neighbor.worktree, "inspect", other)
    initial = git(neighbor, neighbor.remote, "show-ref")
    assert env.identity != neighbor.identity
    assert run(env, "jira", "create", "Show the page count")["key"] == "ENG-1"
    mark("clients prepared")
    if interrupted:
        interrupt(env, digest)
        mark("validation shutdown verified")
    with progress(env) as coordinator:
        assert coordinator.wait(timeout=900) == 0
    mark("validation and prerequisites complete")
    client(repo, "merge", digest, "api")
    local(repo, "progress")
    waiting = client(repo, "inspect", digest)
    assert "data" in waiting["blocker"]
    assert not any(e["ticket"] == "ui" for e in waiting["attempts"] if e["kind"] == "claim")
    merge = client(repo, "merge", digest, "data")
    if interrupted:
        barrier = env.root / "hold-claims"
        barrier.mkdir()
        with progress(env) as coordinator:
            try:
                deadline = time.monotonic() + 8
                while not Store(env.database).inspect(digest)["receipt"]["issues"]["ui"][
                    "released"
                ]:
                    assert coordinator.poll() is None and time.monotonic() < deadline
                    time.sleep(0.05)
            finally:
                coordinator.kill()
                assert coordinator.wait(timeout=5) == -9
        barrier.rename(env.root / "released")
        released = client(repo, "inspect", digest)
        assert not any(e.get("ticket") == "ui" for e in released["observations"])
        assert not any(e["kind"] == "claim" and e["ticket"] == "ui" for e in released["attempts"])
        mark("released ticket interrupted before claim")
    try:
        local(repo, "resume")
        deadline = time.monotonic() + 1200
        count = 0
        while True:
            view = Store(env.database).inspect(digest)
            if len(view["observations"]) != count:
                for event in view["observations"][count:]:
                    print(json.dumps(event), flush=True)
                    if event["kind"] == "sandbox" and event["ticket"] == "ui":
                        status = client(repo, "status")
                        assert "OpenShell" not in status["unavailable"]
                        assert (
                            status["openshell"][digest]["substitutions"] == preview["substitutions"]
                        )
                        (root / f"status-{event['sandbox']}.json").write_text(
                            json.dumps(status, indent=2)
                        )
                count = len(view["observations"])
            if view["receipt"]["issues"]["ui"]["status"] == "waiting":
                break
            assert not any(
                e["kind"] == "blocked" or e.get("code", 0) for e in view["observations"]
            ), view
            assert time.monotonic() < deadline, view
            time.sleep(0.2)
    finally:
        local(repo, "pause")
    saved = client(repo, "inspect", original["link"])
    assert saved["request"] == original["request"] and saved["link"] == original["link"]
    mark("draft and review visible")
    local(repo, "progress")
    assert client(repo, "inspect", digest) == saved
    status = client(repo, "status")
    observed = status["openshell"][digest]
    assert not observed["pending_retirement"]
    assert observed["observed"] == sum(e["kind"] == "sandbox" for e in saved["observations"])
    (root / "status.json").write_text(json.dumps(status, indent=2))
    verify_workers(env, saved, interrupted)
    verify_delivery(env, digest, saved, merge, root, interrupted)
    mark("independent effects verified")
    for name, value in (
        ("inspect", saved),
        ("github", run(env, "github", "history")),
        ("jira", jira_writes(env)),
    ):
        (root / f"{name}.json").write_text(json.dumps(value, indent=2))
    shutil.copytree(
        env.root / "sandboxes", root / "evidence", ignore=shutil.ignore_patterns("owner")
    )
    local(repo, "remove")
    assert not env.root.exists()
    assert client(neighbor.worktree, "inspect", other) == untouched
    assert git(neighbor, neighbor.remote, "show-ref") == initial
    assert not jira_writes(neighbor) and not run(neighbor, "github", "history")
    local(neighbor.worktree, "remove")
    mark("cleanup complete")
    usage = resource.getrusage(resource.RUSAGE_CHILDREN)
    print(
        json.dumps(
            dict(
                child_cpu_s=usage.ru_utime + usage.ru_stime,
                peak_child_kib=usage.ru_maxrss,
                interrupted=interrupted,
                inference_s=0,
                external_s=0,
            )
        )
    )
