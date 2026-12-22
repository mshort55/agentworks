"""Reduced Automated delivery with real local clients and synthetic workers."""

import json
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

from tests.connected.test_local import checkout, local
from tests.connected.test_local_run import client
from tools.local import Environment
from tools.local_run import Store


def test_explicit_progress_distinguishes_claim_from_worker_activity(tmp_path: Path) -> None:
    repo = checkout(tmp_path / "checkout")
    local(repo, "start")
    local(repo, "pause")
    run = client(repo, "preview")["digest"]
    client(repo, "submit", "--approve", run)
    local(repo, "progress")
    saved = client(repo, "inspect", run)
    assert saved["receipt"]["issues"]["change"]["status"] == "waiting"
    for ticket in ("", "change"):
        events = [e for e in saved["progress"] if e.get("ticket") == ticket]
        assert [e["kind"] for e in events] == ["claim", "dispatch", "accepted"]
        worker = [e for e in saved["observations"] if e.get("ticket") == ticket]
        assert [e["kind"] for e in worker] == ["start", "exit"]
        assert worker[0]["pid"] == worker[1]["pid"] > 0
        assert {e["execution"] for e in events + worker} == {events[0]["execution"]}
    assert "synthetic" in saved["blocker"].lower()
    local(repo, "progress")
    assert client(repo, "inspect", run) == saved


def test_lost_reply_resumes_without_a_second_claim(tmp_path: Path) -> None:
    repo = checkout(tmp_path / "checkout")
    local(repo, "start")
    try:
        local(repo, "pause")
        run = client(repo, "preview")["digest"]
        drop(repo, run, "--disconnect")
        saved = client(repo, "inspect", run)
        assert saved["receipt"]["stage"] == "queued" and not saved["observations"]
        assert client(repo, "submit")["link"] == saved["link"]
        assert client(repo, "inspect", run) == client(repo, "inspect", run) == saved
        local(repo, "resume")
        finished = wait_for(repo, run, "accepted", "change")
        for ticket in ("", "change"):
            assert [e["kind"] for e in finished["observations"] if e.get("ticket") == ticket] == [
                "start",
                "exit",
            ]
    finally:
        local(repo, "remove")


def drop(repo: Path, run: str, fault: str) -> None:
    result = subprocess.run(
        [
            sys.executable,
            "-ISB",
            repo / "bin/agentworks",
            "local",
            "submit",
            "--approve",
            run,
            fault,
        ],
        capture_output=True,
        text=True,
        env={},
        timeout=5,
    )
    assert result.returncode != 0 and not result.stdout
    assert "Disconnected after" in result.stderr


def wait_for(repo: Path, run: str, kind: str, ticket: str | None = "") -> dict[str, Any]:
    deadline = time.monotonic() + 5
    while True:
        saved = Store(Environment(repo).database).inspect(run)
        if any(
            e["kind"] == kind and e.get("ticket") == ticket
            for e in saved["progress"] + saved["observations"]
        ):
            return saved
        assert time.monotonic() < deadline, saved
        time.sleep(0.01)


def test_active_disconnect_then_resume_preserves_one_worker(tmp_path: Path) -> None:
    repo = checkout(tmp_path / "checkout")
    state = local(repo, "start")
    run = client(repo, "preview")["digest"]
    hold = Path(state["source"]).parent / "hold-worker"
    hold.touch()
    try:
        drop(repo, run, "--disconnect-after-dispatch")
        wait_for(repo, run, "start")
        local(repo, "pause")
        active = client(repo, "inspect", run)
        assert active["receipt"]["status"] == "running"
        assert client(repo, "submit")["link"] == active["link"]
        assert client(repo, "inspect", run) == client(repo, "inspect", run) == active
        local(repo, "resume")
        hold.unlink()
        finished = wait_for(repo, run, "accepted", "change")
        assert [
            e for e in finished["observations"] if e["kind"] == "start" and not e.get("ticket")
        ] == [e for e in active["observations"] if e["kind"] == "start"]
    finally:
        hold.unlink(missing_ok=True)
        local(repo, "remove")


def test_race_checks_from_same_claim_version(tmp_path: Path) -> None:
    repo = checkout(tmp_path / "checkout")
    state = local(repo, "start")
    source = Path(state["source"])
    path = source / "tickets.json"
    [one] = json.loads(path.read_text())
    path.write_text(json.dumps([one, one | dict(id="next", pr="Second")]))
    run = client(repo, "preview")["digest"]
    gate = source.parent / "hold-claims"
    gate.mkdir()
    try:
        client(repo, "submit", "--approve", run)
        limit = time.monotonic() + 4
        while not list(gate.iterdir()):
            assert time.monotonic() < limit
            time.sleep(0.01)
        with subprocess.Popen(
            [sys.executable, "-ISB", repo / "bin/agentworks", "local", "progress"], env={}
        ) as check:
            try:
                limit = time.monotonic() + 4
                while len(list(gate.iterdir())) != 2:
                    assert time.monotonic() < limit
                    time.sleep(0.01)
                assert {p.read_text() for p in gate.iterdir()} == {"change 4"}
            finally:
                gate.rename(source.parent / "released")
            assert check.wait(timeout=4) == 0
        wait_for(repo, run, "accepted", "change")
        saved = wait_for(repo, run, "accepted", "next")
        attempts = [
            e for e in saved["attempts"] if e["kind"] == "claim" and e.get("ticket") == "change"
        ]
        assert len(attempts) == 2
        for ticket in ("change", "next"):
            assert [e["kind"] for e in saved["progress"] if e.get("ticket") == ticket] == [
                "claim",
                "dispatch",
                "accepted",
            ]
            assert [e["kind"] for e in saved["observations"] if e.get("ticket") == ticket] == [
                "start",
                "exit",
            ]
            assert saved["receipt"]["issues"][ticket]["status"] == "waiting"
    finally:
        local(repo, "remove")


def test_revoked_or_changed_request_cannot_start(tmp_path: Path) -> None:
    repo = checkout(tmp_path / "checkout")
    state = local(repo, "start")
    local(repo, "pause")
    run = client(repo, "preview")["digest"]
    client(repo, "submit", "--approve", run)
    plan = Path(state["source"]) / "plan.md"
    original = plan.read_text()
    plan.write_text("changed")
    assert "changed" in client(repo, "progress", status=1)["error"]
    plan.write_text(original)
    Store(Environment(repo).database).observe(run, dict(kind="revoked"))
    assert "revoked" in client(repo, "progress", status=1)["error"]
    saved = client(repo, "inspect", run)
    assert "revoked" in saved["blocker"] and saved["next_action"]
    assert [e["kind"] for e in saved["attempts"]] == ["runs", "requests"]
    assert [e["kind"] for e in saved["observations"]] == ["blocked", "revoked"]


def test_superseded_worker_result_cannot_overwrite_claim(tmp_path: Path) -> None:
    repo = checkout(tmp_path / "checkout")
    state = local(repo, "start")
    local(repo, "pause")
    run = client(repo, "preview")["digest"]
    client(repo, "submit", "--approve", run)
    hold = Path(state["source"]).parent / "hold-worker"
    hold.touch()
    store = Store(Environment(repo).database)
    with subprocess.Popen(
        [sys.executable, "-ISB", repo / "bin/agentworks", "local", "progress"], env={}
    ) as check:
        try:
            active = wait_for(repo, run, "start")
            superseded = dict(active["receipt"], execution="another")
            event = dict(kind="claim", execution="another")
            store.update(run, active["version"], superseded, event)
        finally:
            hold.unlink()
        assert check.wait(timeout=4) == 0
    saved = client(repo, "inspect", run)
    assert saved["receipt"] == superseded
    assert saved["attempts"][-1] == event
    assert "uncertain" in saved["blocker"] and saved["next_action"]


def test_unrelated_storage_error_is_not_a_version_conflict(tmp_path: Path) -> None:
    from contextlib import closing

    repo = checkout(tmp_path / "checkout")
    local(repo, "start")
    local(repo, "pause")
    run = client(repo, "preview")["digest"]
    client(repo, "submit", "--approve", run)
    store = Store(Environment(repo).database)
    with closing(store.connect(write=True)) as db:
        db.execute(
            "CREATE TRIGGER fail BEFORE UPDATE ON records BEGIN SELECT RAISE(ABORT, 'storage failure'); END"
        )
    assert "storage failure" in client(repo, "progress", status=1)["error"]
    saved = client(repo, "inspect", run)
    assert [e["kind"] for e in saved["attempts"]] == ["runs", "requests", "claim"]
    assert [e["kind"] for e in saved["progress"]] == ["runs", "requests"]


def test_start_revisits_saved_runs_even_when_earlier_inputs_changed(tmp_path: Path) -> None:
    repo = checkout(tmp_path / "checkout")
    state = local(repo, "start")
    local(repo, "pause")
    old = client(repo, "preview")["digest"]
    client(repo, "submit", "--approve", old)
    (Path(state["source"]) / "plan.md").write_text("A new experiment")
    run = client(repo, "preview")["digest"]
    client(repo, "submit", "--approve", run)
    local(repo, "stop")
    env = Environment(repo)
    # Simulate interruption after unpausing, before starting the scheduler.
    env.paused.rmdir()
    local(repo, "start")
    try:
        wait_for(repo, run, "accepted", "change")
        blocked = client(repo, "inspect", old)
        assert "changed" in blocked["blocker"]
        assert [e["kind"] for e in blocked["attempts"]] == ["runs", "requests"]
    finally:
        local(repo, "remove")


def test_submission_terminal_can_close_during_validation(tmp_path: Path) -> None:
    import os
    import select
    import signal

    repo = checkout(tmp_path / "checkout")
    state = local(repo, "start")
    run = client(repo, "preview")["digest"]
    hold = Path(state["source"]).parent / "hold-worker"
    hold.touch()
    master, slave = os.openpty()
    session = """
import fcntl, signal, subprocess, sys, termios
fcntl.ioctl(0, termios.TIOCSCTTY, 0)
subprocess.run(sys.argv[1:], check=True)
signal.pause()
"""
    try:
        with subprocess.Popen(
            [
                sys.executable,
                "-ISB",
                "-c",
                session,
                sys.executable,
                "-ISB",
                repo / "bin/agentworks",
                "local",
                "submit",
                "--approve",
                run,
            ],
            stdin=slave,
            stdout=slave,
            stderr=slave,
            start_new_session=True,
            env={},
        ) as terminal:
            try:
                assert select.select([master], [], [], 3)[0]
                assert run.encode() in os.read(master, 4096)
                wait_for(repo, run, "start")
            finally:
                os.close(master)
                os.close(slave)
            assert terminal.wait(timeout=3) == -signal.SIGHUP
        hold.unlink()
        finished = wait_for(repo, run, "accepted", "change")
        assert finished["receipt"]["issues"]["change"]["status"] == "waiting"
    finally:
        hold.unlink(missing_ok=True)
        local(repo, "remove")


def test_edited_runtime_stops_automatic_and_explicit_dispatch(tmp_path: Path) -> None:
    repo = checkout(tmp_path / "checkout")
    state = local(repo, "start")
    run = client(repo, "preview")["digest"]
    hold = Environment(repo).root / "hold-claim"
    hold.touch()
    try:
        client(repo, "submit", "--approve", run)
        wait_for(repo, run, "claim")
        for name in ("tools/local_progress.py", "tools/local_worker.py"):
            with (repo / name).open("a") as file:
                file.write("\n# local edit\n")
        hold.unlink()
        assert local(repo, "status")["stale"] == ["code"]
        assert "refresh" in client(repo, "progress", status=1)["error"]
        saved = wait_for(repo, run, "blocked", None)
        assert "refresh" in saved["observations"][-1]["reason"]
        assert [e["kind"] for e in saved["attempts"]] == ["runs", "requests", "claim"]
        fresh = local(repo, "refresh")
        assert fresh["snapshot"]["code"] != state["snapshot"]["code"]
        local(repo, "progress")
        assert client(repo, "inspect", run)["attempts"] == saved["attempts"]
    finally:
        hold.unlink(missing_ok=True)
        local(repo, "remove")
