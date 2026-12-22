"""Kill real reduced coordinators. No gateway, live providers or models."""

import json
import subprocess
import sys
import time
from pathlib import Path

import pytest
from agentworks import results

from tests.connected.test_local import checkout, local
from tests.connected.test_local_progress import wait_for
from tests.connected.test_local_run import client, paused
from tools.local import Environment
from tools.local_effects import Provider
from tools.local_run import Store


def submit(tmp_path: Path) -> tuple[Environment, str]:
    repo = checkout(tmp_path / "checkout")
    paused(repo)
    run = client(repo, "preview")["digest"]
    client(repo, "submit", "--approve", run)
    return Environment(repo), run


def progress(env: Environment) -> subprocess.Popen[bytes]:
    return subprocess.Popen(
        [sys.executable, "-ISB", env.worktree / "bin/agentworks", "local", "progress"], env={}
    )


def test_claim_with_no_launch_witness_stays_blocked(tmp_path: Path) -> None:
    env, run = submit(tmp_path)
    hold = env.root / "hold-claim"
    hold.touch()
    with progress(env) as coordinator:
        try:
            wait_for(env.worktree, run, "claim")
        finally:
            coordinator.kill()
    hold.unlink()
    local(env.worktree, "progress")
    saved = client(env.worktree, "inspect", run)
    assert "launch" in saved["blocker"]
    assert [e["kind"] for e in saved["attempts"]] == ["runs", "requests", "claim"]
    assert not saved["observations"]


def test_worker_and_surviving_child_block_replacement(tmp_path: Path) -> None:
    env, run = submit(tmp_path)
    worker, child = env.root / "hold-worker", env.root / "hold-child"
    worker.touch()
    child.touch()
    try:
        with progress(env) as coordinator:
            try:
                wait_for(env.worktree, run, "start")
            finally:
                coordinator.kill()
        local(env.worktree, "progress")
        active = client(env.worktree, "inspect", run)
        assert "started" in active["blocker"]
        worker.unlink()
        wait_for(env.worktree, run, "exit")
        local(env.worktree, "progress")
        waiting = client(env.worktree, "inspect", run)
        assert "descendant" in waiting["blocker"]
        assert any(o["kind"] == "child" for o in waiting["observations"])
        assert waiting["attempts"] == active["attempts"]
        assert len([o for o in waiting["observations"] if o["kind"] == "start"]) == 1
    finally:
        worker.unlink(missing_ok=True)
        child.unlink()
    proof = wait_for(env.worktree, run, "shutdown")
    assert proof["progress"][-1]["execution"] == active["receipt"]["execution"]


def interrupt(env: Environment, run: str) -> str:
    hold = env.root / "hold-result"
    hold.touch()
    store = Store(env.database)
    view = store.inspect(run)
    before = len(view["observations"])
    with progress(env) as coordinator:
        try:
            execution = wait_activity(store, run, before, "exit")
        finally:
            coordinator.kill()
    hold.unlink()
    assert wait_activity(store, run, len(view["progress"]), "shutdown") == execution
    return execution


def wait_activity(store: Store, run: str, before: int, kind: str) -> str:
    deadline = time.monotonic() + 4
    while True:
        category = "progress" if kind == "shutdown" else "observations"
        for event in store.inspect(run)[category][before:]:
            if event["kind"] == kind:
                return event["execution"]
        assert time.monotonic() < deadline, store.inspect(run)
        time.sleep(0.01)


def test_racing_recovery_replaces_only_once_and_reuses_the_issue(tmp_path: Path) -> None:
    env, run = submit(tmp_path)
    first = interrupt(env, run)
    original = Provider(env, run).inspect()
    gate = env.root / "hold-claims"
    gate.mkdir()
    with progress(env) as one, progress(env) as two:
        try:
            deadline = time.monotonic() + 4
            while len(list(gate.iterdir())) < 2:
                assert one.poll() is None and two.poll() is None
                assert time.monotonic() < deadline
                time.sleep(0.01)
            assert {p.read_text() for p in gate.iterdir()} == {"validation 4"}
        finally:
            gate.rename(env.root / "released")
        assert one.wait(timeout=4) == two.wait(timeout=4) == 0
    view = client(env.worktree, "inspect", run)
    second = view["receipt"]["execution"]
    assert second != first and view["receipt"]["stage"] == "delivery"
    for category, kind in (("progress", "claim"), ("observations", "start")):
        assert [
            e["execution"] for e in view[category] if e.get("ticket") == "" and e["kind"] == kind
        ] == [first, second]
    assert original["attempts"] == [first] and Provider(env, run).inspect() == original


def test_interrupted_replacement_requires_authorized_retry(tmp_path: Path) -> None:
    env, run = submit(tmp_path)
    repo = env.worktree
    first, second = interrupt(env, run), interrupt(env, run)
    local(repo, "progress")
    failed = client(repo, "inspect", run)
    assert failed["receipt"]["status"] == "failed"
    assert "Retry" in failed["next_action"] and second in failed["next_action"]
    local(repo, "progress")
    assert client(repo, "inspect", run) == failed
    assert "failed execution" in client(repo, "retry", run, "--approve", first, status=1)["error"]
    retry = ("retry", run, "--approve", second)
    path = env.source / "plan.md"
    original = path.read_bytes()
    path.write_text("Changed selection")
    assert "changed" in client(repo, *retry, status=1)["error"]
    path.write_bytes(original)
    provider = Provider(env, run)
    provider.fault("delay")
    assert "confirmation" in client(repo, *retry, status=1)["error"]
    provider.fault(None)
    assert client(repo, "inspect", run) == failed
    client(repo, *retry)
    assert "failed execution" in client(repo, *retry, status=1)["error"]
    final = client(repo, "inspect", run)
    accepted = final["receipt"]
    assert accepted["stage"] == "delivery" and accepted["execution"] not in (first, second)
    late = dict(
        run=run,
        revision=run,
        execution=second,
        stage="validate",
        outcome="complete",
        evidence=dict(items=accepted["plan"], examined=accepted["files"]),
    )
    with pytest.raises(ValueError, match="Stale"):
        results.accept(accepted, json.dumps(late))
    assert client(repo, "inspect", run)["receipt"] == accepted
    assert provider.inspect()["attempts"] == [first]
    assert provider.inspect()["issues"][0]["execution"] == first
    assert [e["execution"] for e in final["observations"] if e["kind"] == "start"] == [
        first,
        second,
        accepted["execution"],
    ]
    assert [e["execution"] for e in final["progress"] if e["kind"] == "accepted"] == [
        accepted["execution"]
    ]


def test_lost_observer_cannot_be_replaced_by_mismatched_shutdown(tmp_path: Path) -> None:
    import os
    import signal

    env, run = submit(tmp_path)
    hold = env.root / "hold-child"
    hold.touch()
    with progress(env) as coordinator:
        try:
            saved = wait_for(env.worktree, run, "exit")
            observed = saved["observations"][-1]
            with os.fdopen(os.pidfd_open(observed["observer"]), "rb", buffering=0) as observer:
                coordinator.kill()
                signal.pidfd_send_signal(observer.fileno(), signal.SIGKILL)
        finally:
            hold.unlink()
    local(env.worktree, "progress")
    assert "descendant" in client(env.worktree, "inspect", run)["blocker"]
    Store(env.database).observe(run, dict(observed, kind="shutdown"))
    local(env.worktree, "progress")
    blocked = client(env.worktree, "inspect", run)
    assert "does not match" in blocked["blocker"]
    assert blocked["attempts"] == saved["attempts"]
    assert len([e for e in blocked["observations"] if e["kind"] == "start"]) == 1


@pytest.mark.parametrize(
    ("change", "reason"),
    [("observer", "does not match"), ("approval", "revoked"), ("issue", "changed")],
)
def test_recovery_checks_current_evidence_at_claim(
    tmp_path: Path, change: str, reason: str
) -> None:
    env, run = submit(tmp_path)
    first = interrupt(env, run)
    prior = client(env.worktree, "inspect", run)
    gate = env.root / "hold-claims"
    gate.mkdir()
    with progress(env) as coordinator:
        try:
            deadline = time.monotonic() + 4
            while not list(gate.iterdir()):
                assert time.monotonic() < deadline
                time.sleep(0.01)
            if change == "observer":
                proof = prior["progress"][-1]
                Store(env.database).observe(run, dict(proof, observer="another"))
            elif change == "approval":
                Store(env.database).observe(run, dict(kind="revoked"))
            else:
                Provider(env, run).remove()
        finally:
            gate.rename(env.root / "released")
        coordinator.wait(timeout=4)
    saved = client(env.worktree, "inspect", run)
    assert saved["receipt"]["execution"] == first
    assert reason in saved["blocker"]
    assert saved["attempts"] == prior["attempts"]
