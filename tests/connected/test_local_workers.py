"""Select a recording worker in a disposable checkout. No sandbox or service."""

import json
import shutil
from pathlib import Path

import pytest

from tests.connected.test_dependent_delivery import ui_counts
from tests.connected.test_local import checkout, local
from tests.connected.test_local_progress import wait_for
from tests.connected.test_local_recovery import progress
from tests.connected.test_local_run import client, paused
from tools.local import Environment
from tools.local_run import Store

WORKER = ("--worker", "recording")


def test_unknown_worker_cannot_fall_back_to_a_host_process(tmp_path: Path) -> None:
    repo = checkout(tmp_path / "checkout")
    paused(repo)
    assert "worker" in client(repo, "preview", *WORKER, status=1)["error"]
    assert not Environment(repo).database.exists()


def submitted(tmp_path: Path) -> tuple[Environment, str]:
    repo = checkout(tmp_path / "checkout")
    # Register only in this candidate, including the scheduler's staged copy.
    shutil.copyfile(
        Path(__file__).with_name("recording_worker.py"), repo / "tools/recording_worker.py"
    )
    with (repo / "tools/local_execution.py").open("a") as module:
        module.write(
            "\nfrom tools.recording_worker import recording\nWORKERS['recording'] = recording\n"
        )
    env = Environment(repo)
    paused(repo)
    (env.root / "image").write_text("first")
    [item] = json.loads((env.source / "tickets.json").read_text())
    tickets = [dict(item, id=name, pr=name) for name in ("api", "data", "ui")]
    tickets[-1]["depends_on"] = ["merge:api", "merge:data"]
    (env.source / "delivery.json").write_text(json.dumps(tickets))
    files = ("--tickets", "delivery.json")
    preview = client(repo, "preview", *files, *WORKER)
    run = preview["digest"]
    assert preview["worker"] == dict(name="recording", inputs="first")
    assert client(repo, "preview", *files)["digest"] != run
    assert "approve" in client(repo, "submit", *files, "--approve", run, status=1)["error"]
    client(repo, "submit", *files, *WORKER, "--approve", run)
    assert client(repo, "inspect", run)["request"]["selection"]["worker"] == preview["worker"]
    return env, run


def starts(env: Environment) -> list[str]:
    return (env.root / "starts").read_text().splitlines()


@pytest.mark.parametrize("automatic", [False, True])
def test_selected_worker_resumes_a_saved_release(tmp_path: Path, automatic: bool) -> None:
    env, run = submitted(tmp_path)
    repo = env.worktree
    local(repo, "progress")
    for ticket in ("api", "data"):
        client(repo, "merge", run, ticket)
    barrier = env.root / "hold-claims"
    barrier.mkdir()
    with progress(env) as coordinator:
        try:
            wait_for(repo, run, "release", "ui")
            assert starts(env) == ["validate", "api", "data"]
        finally:
            coordinator.kill()
            assert coordinator.wait(timeout=5) == -9
    barrier.rename(env.root / "released")
    try:
        if automatic:
            local(repo, "resume")
            wait_for(repo, run, "accepted", "ui")
        local(repo, "progress")
        local(repo, "progress")
        view = client(repo, "inspect", run)
        assert ui_counts(view) == (1, 1, 1)
        assert starts(env) == ["validate", "api", "data", "ui"]
        assert view["receipt"]["issues"]["ui"]["blocker"]["reason"] == "Recorded ui"
        assert "--scripted" not in view["next_action"]
    finally:
        local(repo, "remove")


@pytest.mark.parametrize("change", ["missing", "different"])
def test_worker_inputs_rechecked_before_claim(tmp_path: Path, change: str) -> None:
    env, run = submitted(tmp_path)
    image = env.root / "image"
    if change == "missing":
        image.unlink()
    else:
        image.write_text("second")
    error = client(env.worktree, "progress", status=1)["error"]
    assert "worker" in error.lower()
    saved = client(env.worktree, "inspect", run)
    assert [event["kind"] for event in saved["attempts"]] == ["runs", "requests"]
    assert not (env.root / "starts").exists()


def test_host_shutdown_cannot_authorize_other_worker_replacement(tmp_path: Path) -> None:
    env, run = submitted(tmp_path)
    repo = env.worktree
    (env.root / "lose-result").touch()
    assert "missing" in client(repo, "progress", status=1)["error"]
    (env.root / "lose-result").unlink()
    store = Store(env.database)
    view = store.inspect(run)
    node = view["receipt"]
    identity = dict(
        run=run,
        revision=run,
        stage="validate",
        execution=node["execution"],
        pid=123,
        observer=456,
        ticket="",
    )
    store.observe(run, dict(kind="exit", **identity))
    store.update(run, view["version"], node, dict(kind="shutdown", **identity))
    local(repo, "progress")
    saved = client(repo, "inspect", run)
    assert starts(env) == ["validate"]
    assert "recording" in saved["blocker"].lower()
    assert [e["kind"] for e in saved["attempts"]] == [
        "runs",
        "requests",
        "claim",
        "dispatch",
        "shutdown",
    ]


def test_changed_worker_after_claim_stops_dispatch(tmp_path: Path) -> None:
    env, run = submitted(tmp_path)
    repo = env.worktree
    hold = env.root / "hold-claim"
    hold.touch()
    with progress(env) as coordinator:
        try:
            wait_for(repo, run, "claim")
            (env.root / "image").write_text("second")
        finally:
            hold.unlink()
        assert coordinator.wait(timeout=5) == 1
    saved = client(repo, "inspect", run)
    assert "worker inputs changed" in saved["blocker"]
    (env.root / "image").write_text("first")
    local(repo, "progress")
    assert [e["kind"] for e in saved["attempts"]] == ["runs", "requests", "claim"]
    assert client(repo, "inspect", run)["attempts"] == saved["attempts"]
    assert not (env.root / "starts").exists()


def test_missing_saved_worker_blocks_delivery_without_stopping_the_scheduler(
    tmp_path: Path,
) -> None:
    env, run = submitted(tmp_path)
    repo = env.worktree
    local(repo, "progress")
    store = Store(env.database)
    saved = store.inspect(run)
    saved["request"]["selection"].pop("worker")
    with store.connect(write=True) as db:
        db.execute(
            "UPDATE records SET data=? WHERE path=?",
            (json.dumps(saved["request"]).encode(), f"requests/{run}.json"),
        )
    db.close()
    try:
        local(repo, "resume")
        other = client(repo, "preview")["digest"]
        client(repo, "submit", "--approve", other)
        wait_for(repo, other, "accepted", "change")
        assert "Conflicting" in client(repo, "inspect", run)["blocker"]
        assert store.inspect(run)["attempts"] == saved["attempts"]
        assert starts(env) == ["validate", "api", "data"]
    finally:
        local(repo, "remove")
