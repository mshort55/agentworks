"""Exercise Automated submission in a synthetic worktree from independent clients."""

import json
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from tests.connected.test_local import checkout, local
from tools.local import Environment
from tools.local_run import Store, check_authority


def paused(repo: Path) -> dict[str, Any]:
    state = local(repo, "start")
    local(repo, "pause")
    return state


def client(repo: Path, *args: str, status: int = 0) -> dict[str, Any]:
    result = subprocess.run(
        [sys.executable, "-ISB", repo / "bin/agentworks", "local", *args, "--json"],
        env={},
        cwd=repo,
        capture_output=True,
        text=True,
        timeout=5,
    )
    assert result.returncode == status, (result.stdout, result.stderr)
    return json.loads(result.stdout)


def test_preview_shows_exact_automated_scope(tmp_path: Path) -> None:
    repo = checkout(tmp_path / "checkout")
    source = Path(paused(repo)["source"])
    (source / "notes.md").write_text("Allow blue only.\n")
    preview = client(repo, "preview", "--file", "notes.md")
    assert "Automated" in preview["authority"]
    assert preview["files"]["notes.md"] == "Allow blue only.\n"
    assert preview["files"]["plan.md"] == "Deliver a local change for review.\n"
    assert preview["plans"] == ["plan.md"]
    assert preview["targets"] == ["local/source"]
    assert preview["tickets"] == json.loads((source / "tickets.json").read_text())
    assert preview["tickets"][0]["pr"] and preview["tickets"][0]["depends_on"] == []
    assert len(preview["digest"]) == 64


def test_selection_cannot_read_outside_the_disposable_source(tmp_path: Path) -> None:
    repo = checkout(tmp_path / "checkout")
    source = Path(paused(repo)["source"])
    foreign = tmp_path / "unselected"
    foreign.write_text("foreign private content")
    (source / "redirect").symlink_to(foreign)
    for path in (str(foreign), "redirect", "../home/.gitconfig"):
        error = client(repo, "preview", "--file", path, status=1)
        assert "source" in error["error"] and "foreign private content" not in str(error)


def test_tickets_must_match_the_approved_destinations(tmp_path: Path) -> None:
    repo = checkout(tmp_path / "checkout")
    source = Path(paused(repo)["source"])
    path = source / "tickets.json"
    [ticket] = json.loads(path.read_text())
    path.write_text(json.dumps([ticket | {"push_target": "foreign/project"}]))
    assert "destination" in client(repo, "preview", status=1)["error"]


def test_lost_queued_reply_replays_without_writes_or_dispatch(tmp_path: Path) -> None:
    repo = checkout(tmp_path / "checkout")
    source = Path(paused(repo)["source"])
    run = client(repo, "preview")["digest"]
    submit = ["submit", "--approve", run]
    disconnect = subprocess.run(
        [sys.executable, "-ISB", repo / "bin/agentworks", "local", *submit, "--disconnect"],
        cwd=repo,
        env={},
        timeout=5,
        capture_output=True,
    )
    assert disconnect.returncode != 0 and not disconnect.stdout
    saved = client(repo, "inspect", run)
    assert saved["receipt"] == dict(stage="queued", status="queued", run=run)
    assert saved["request"]["operation"] == "submit"
    assert [e["kind"] for e in saved["attempts"]] == ["runs", "requests"]
    assert saved["observations"] == [] and saved["blocker"] and saved["next_action"]
    assert saved["version"] == 1
    assert (source.parent / "runs.sqlite3").stat().st_mode & 0o077 == 0
    assert client(repo, *submit)["link"] == saved["link"]
    assert client(repo, "inspect", saved["link"]) == saved
    (source / "plan.md").write_text("A later experiment")
    assert client(repo, "inspect", run) == saved
    assert saved["files"]["plan.md"] == "Deliver a local change for review.\n"


def test_active_replay_preserves_claim_without_inventing_a_start(tmp_path: Path) -> None:
    repo = checkout(tmp_path / "checkout")
    paused(repo)
    run = client(repo, "preview")["digest"]
    link = client(repo, "submit", "--approve", run)["link"]
    store = Store(Environment(repo).database)
    [saved] = store.runs()
    assert saved == run
    view = store.inspect(run)
    record = dict(
        run=run,
        stage="validate",
        status="running",
        execution="first",
        release=view["request"]["release"],
        delivery_enabled=True,
    )
    event = dict(kind="claim", execution="first")
    store.update(run, view["version"], record, event)
    before = client(repo, "inspect", link)
    assert before["progress"][-1] == event
    assert before["version"] == 2 and before["receipt"] == record
    assert before["observations"] == [] and "uncertain" in before["blocker"]
    assert client(repo, "submit")["link"] == link
    assert client(repo, "inspect", link) == client(repo, "inspect", link) == before
    observed = dict(kind="start", execution="first")
    store.observe(run, observed)
    assert client(repo, "inspect", run)["observations"] == [observed]


def test_only_exact_queued_reservation_is_repairable_after_approval(tmp_path: Path) -> None:
    repo = checkout(tmp_path / "checkout")
    paused(repo)
    run = client(repo, "preview")["digest"]
    store = Store(Environment(repo).database)
    queued = dict(run=run, status="queued", stage="queued")
    store.create_once(f"runs/{run}.json", json.dumps(queued).encode())
    before = client(repo, "inspect", run)
    assert before["request"] is None and "missing" in before["blocker"].lower()
    assert "approve" in client(repo, "submit", status=1)["error"]
    assert client(repo, "inspect", run) == before
    assert client(repo, "submit", "--approve", run)["link"] == before["link"]
    repaired = client(repo, "inspect", run)
    assert repaired["receipt"] == queued and repaired["request"]["operation"] == "submit"
    assert [e["kind"] for e in repaired["attempts"]] == ["runs", "requests"]


def test_missing_active_request_stops_without_attempting_repair(tmp_path: Path) -> None:
    repo = checkout(tmp_path / "checkout")
    paused(repo)
    run = client(repo, "preview")["digest"]
    store = Store(Environment(repo).database)
    active = dict(run=run, status="running", stage="validate", execution="first")
    store.create_once(f"runs/{run}.json", json.dumps(active).encode())
    before = client(repo, "inspect", run)
    assert "Do not resubmit" in before["next_action"]
    assert "Missing" in client(repo, "submit", "--approve", run, status=1)["error"]
    assert client(repo, "inspect", run) == before


@pytest.mark.parametrize(
    ("field", "value"), [("selection", "0" * 64), ("push_target", "foreign/target")]
)
def test_conflicting_saved_destination_cannot_be_replayed_or_repaired(
    tmp_path: Path, field: str, value: str
) -> None:
    repo = checkout(tmp_path / "checkout")
    paused(repo)
    run = client(repo, "preview")["digest"]
    client(repo, "submit", "--approve", run)
    saved = client(repo, "inspect", run)
    request = saved["request"]
    request["destinations"]["local/source"][field] = value
    local(repo, "reset")
    store = Store(Environment(repo).database)
    store.create_once(f"runs/{run}.json", json.dumps(saved["receipt"]).encode())
    store.create_once(f"requests/{run}.json", json.dumps(request).encode())
    before = client(repo, "inspect", run)
    assert "Conflicting" in client(repo, "submit", "--approve", run, status=1)["error"]
    assert "Conflicting" in before["blocker"]
    assert client(repo, "inspect", run) == before


def test_changed_inputs_and_candidate_block_progress_until_restored(tmp_path: Path) -> None:
    repo = checkout(tmp_path / "checkout")
    state = paused(repo)
    source = Path(state["source"])
    run = client(repo, "preview")["digest"]
    client(repo, "submit", "--approve", run)
    env = Environment(repo)
    request = Store(env.database).inspect(run)["request"]
    assert request["release"] != run
    with env.locked():
        check_authority(env, request)
    plan = source / "plan.md"
    original = plan.read_bytes()
    for path in (plan, repo / "automation/agentworks/cli.py"):
        with path.open("a") as file:
            file.write("\n# edited")
        if path != plan:
            local(repo, "refresh")
        with env.locked(), pytest.raises(ValueError, match="changed"):
            check_authority(env, request)
        plan.write_bytes(original)


def test_stopped_run_remains_inspectable_without_dispatch(tmp_path: Path) -> None:
    repo = checkout(tmp_path / "checkout")
    paused(repo)
    run = client(repo, "preview")["digest"]
    client(repo, "submit", "--approve", run)
    before = client(repo, "inspect", run)
    local(repo, "stop")
    assert client(repo, "inspect", run) == before


def test_breakdown_change_needs_a_new_approval(tmp_path: Path) -> None:
    repo = checkout(tmp_path / "checkout")
    source = Path(paused(repo)["source"])
    path = source / "tickets.json"
    [one] = json.loads(path.read_text())
    two = one | dict(id="followup", pr="Follow-up", target="local/ui", push_target="local/ui")
    path.write_text(json.dumps([one, two]))
    targets = ["--target", "local/source", "--target", "local/ui"]
    old = client(repo, "preview", *targets)
    two["depends_on"] = ["merge:change"]
    path.write_text(json.dumps([one, two]))
    assert (
        "approve" in client(repo, "submit", *targets, "--approve", old["digest"], status=1)["error"]
    )
    assert Store(Environment(repo).database).runs() == []
    preview = client(repo, "preview", *targets)
    assert preview["tickets"] == [one, two]
    assert preview["digest"] != old["digest"]
    link = client(repo, "submit", *targets, "--approve", preview["digest"])["link"]
    assert client(repo, "inspect", link)["files"]["tickets.json"] == path.read_text()


def test_revoked_reservation_cannot_be_repaired(tmp_path: Path) -> None:
    repo = checkout(tmp_path / "checkout")
    paused(repo)
    run = client(repo, "preview")["digest"]
    store = Store(Environment(repo).database)
    queued = dict(run=run, status="queued", stage="queued")
    store.create_once(f"runs/{run}.json", json.dumps(queued).encode())
    store.observe(run, dict(kind="revoked"))
    before = client(repo, "inspect", run)
    assert "revoked" in client(repo, "submit", "--approve", run, status=1)["error"]
    assert "revoked" in before["blocker"]
    assert client(repo, "inspect", run) == before
