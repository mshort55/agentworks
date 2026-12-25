"""Observe protected sandbox commands through local progress and a private substitute."""

import json
import shutil
import subprocess
import sys
import time
from pathlib import Path

from tests.connected.test_local import checkout
from tests.connected.test_local_openshell import configure_openshell
from tests.connected.test_local_recovery import progress
from tests.connected.test_local_run import client, paused
from tests.infra.automated_offline import prepare
from tests.infra.test_local_guided import git
from tools.local import Environment
from tools.local_effects import Provider
from tools.local_run import Store


def selected(
    home: Path, *, policy_text: str = '{"filesystem_policy":{"read_only":[]}}'
) -> tuple[Environment, str]:
    repo = checkout(home / "candidate")
    paused(repo)
    env = Environment(repo)
    prepare(env)
    cli = home / "openshell"
    shutil.copyfile(Path(__file__).with_name("sandbox_service.py"), cli)
    cli.chmod(0o700)
    (home / "docker").symlink_to(cli)
    policy = home / "policy"
    policy.write_text(policy_text)
    configure_openshell(env, home, policy, cli)
    args = ["--worker", "openshell", "--tickets", "delivery.json"]
    run = client(repo, "preview", *args)["digest"]
    client(repo, "submit", *args, "--approve", run)
    return env, run


def draft(env: Environment, run: str) -> None:
    repo = env.worktree
    client(repo, "progress")
    for ticket in ("api", "data"):
        client(repo, "merge", run, ticket)
    tree = env.source
    git(env, tree, "fetch", "origin", "main")
    git(env, tree, "switch", "-c", "fix/pages", "FETCH_HEAD")
    base = git(env, tree, "rev-parse", "HEAD")
    (tree / "page.txt").write_text("Page 1 of 2\n")
    git(env, tree, "add", "page.txt")
    git(
        env,
        tree,
        "commit",
        "-s",
        "-m",
        "ENG-1 Show the page count",
        "-m",
        "Co-authored with agentworks AI agents",
    )
    head = git(env, tree, "rev-parse", "HEAD")
    git(env, tree, "clone", "--bare", "--no-local", ".", str(env.root / "implementation.git"))
    store = Store(env.database)
    saved = store.inspect(run)
    receipt = saved["receipt"]
    node = receipt["issues"]["ui"]
    node.update(stage="draft", released=True, implementation=dict(start=base, tested=head))
    for number, ticket in enumerate(("api", "data"), 1):
        ref = f"refs/agentworks/{run}/pull/{number}/merge"
        merge = git(env, env.remote, "rev-parse", ref)
        node["gates"][ticket].update(pr=f"local://{run}/pull/{number}", merge=merge)
    store.update(run, saved["version"], receipt, dict(kind="accepted", ticket="ui"))


def test_inspect_reports_failed_ui_after_private_issue_disappears(tmp_path: Path) -> None:
    env, run = selected(tmp_path)
    repo = env.worktree
    client(repo, "progress")
    for ticket in ("api", "data"):
        client(repo, "merge", run, ticket)
    provider = Provider(env, run)
    [issue] = provider.inspect()["issues"]
    provider.remove()
    commands = (tmp_path / "commands").read_bytes()

    client(repo, "progress")
    view = client(repo, "inspect", run)
    ui = view["receipt"]["issues"]["ui"]
    assert ui["released"] and ui["status"] == "failed"
    assert not any(e["kind"] == "dispatch" and e["ticket"] == "ui" for e in view["progress"])
    assert provider.inspect() == dict(attempts=[issue["execution"]], issues=[])
    assert (tmp_path / "commands").read_bytes() == commands
    assert view["blocker"] == "ui failed. Private run issue changed before use"
    assert view["next_action"] == "Inspect worker and provider history before any further action."


def test_revocation_during_checkout_prevents_a_publisher_start(tmp_path: Path) -> None:
    env, run = selected(tmp_path)
    draft(env, run)
    commands = tmp_path / "commands"
    repo = env.worktree
    cmd = [sys.executable, "-ISB", repo / "bin/agentworks", "local", "progress", "--json"]
    with subprocess.Popen(cmd, cwd=repo, env={}, stdout=subprocess.PIPE) as child:
        try:
            deadline = time.monotonic() + 10
            while not (tmp_path / "checked-out").exists():
                assert child.poll() is None and time.monotonic() < deadline
                time.sleep(0.01)
            before = len(commands.read_text().splitlines())
            Store(env.database).observe(run, dict(kind="revoked"))
        finally:
            (tmp_path / "resume").touch()
        child.communicate(timeout=15)
        assert child.returncode == 1
    calls = [json.loads(line) for line in commands.read_text().splitlines()[before:]]
    assert not any(c[5:7] == ["sandbox", "create"] for c in calls)
    assert any(c[5:7] == ["sandbox", "delete"] for c in calls)
    assert client(repo, "inspect", run)["blocker"] == "Approval revoked."
    stop = client(repo, "stop")
    assert stop["termination"] == "verified"
    status = client(repo, "status")
    assert status["openshell"][run]["pending_retirement"] == []
    assert stop["openshell"][run]["pending_retirement"] == []


def test_changed_policy_during_preflight_cannot_start_a_sandbox(tmp_path: Path) -> None:
    env, run = selected(tmp_path)
    (tmp_path / "replace-policy").write_text('{"filesystem_policy":{"read_only":["/etc"]}}')
    client(env.worktree, "progress", status=1)
    calls = [json.loads(line) for line in (tmp_path / "commands").read_text().splitlines()]
    assert not (tmp_path / "replace-policy").exists()
    assert not any(c[5:7] == ["sandbox", "create"] for c in calls)
    view = client(env.worktree, "inspect", run)
    assert not any(e["kind"] == "sandbox" for e in view["observations"])


def test_invalid_policy_before_create_still_allows_cleanup(tmp_path: Path) -> None:
    env, _ = selected(tmp_path, policy_text="{}")
    client(env.worktree, "progress", status=1)
    calls = [json.loads(line) for line in (tmp_path / "commands").read_text().splitlines()]
    assert not any(c[5:7] == ["sandbox", "create"] for c in calls)
    assert client(env.worktree, "stop")["termination"] == "verified"
    assert client(env.worktree, "remove")["removed"]


def test_status_distinguishes_base_readiness_from_openshell_activity(tmp_path: Path) -> None:
    env, run = selected(tmp_path)
    repo = env.worktree
    hold = tmp_path / "hold-validation"
    hold.touch()
    assert "OpenShell" in client(repo, "status")["unavailable"]
    with progress(env) as worker:
        try:
            deadline = time.monotonic() + 10
            while not (tmp_path / "validating").exists():
                assert worker.poll() is None and time.monotonic() < deadline
                time.sleep(0.01)
            sandbox = json.loads((tmp_path / "active.json").read_bytes())["id"]
            status = client(repo, "status")
            assert status["ready"] and status["mode"] == "reduced"
            assert "OpenShell" not in status["unavailable"]
            assert "Docker" not in status["unavailable"]
            assert "OpenShell" in status["substitutions"]["worker"]
            assert status["openshell"][run]["pending_retirement"] == [sandbox]
        finally:
            hold.unlink()
        assert worker.wait(timeout=20) == 0
    observed = client(repo, "status")["openshell"][run]
    assert observed["pending_retirement"] == []
    assert observed["observed"] == 3


def text_status(repo: Path) -> str:
    return subprocess.check_output(
        [sys.executable, "-ISB", repo / "bin/agentworks", "local", "status"],
        env={},
        cwd=repo,
        text=True,
        timeout=5,
    )


def test_lost_create_reply_leaves_a_visible_reservation(tmp_path: Path) -> None:
    env, run = selected(tmp_path)
    repo = env.worktree
    fault = tmp_path / "lose-create-reply"
    fault.touch()
    client(repo, "progress", status=1)
    assert not fault.exists()
    active = json.loads((tmp_path / "active.json").read_bytes())
    commands = (tmp_path / "commands").read_bytes()
    status = client(repo, "status")
    assert status["unresolved_sandboxes"] == [active["name"]]
    assert run not in status.get("openshell", {})
    assert "OpenShell" in status["unavailable"]
    report = text_status(repo)
    assert "retirement uncertain" in report and active["name"] in report
    assert active["id"] not in report and active["id"] not in str(status)
    assert "retirement uncertain" in client(repo, "stop", status=1)["error"]
    assert (tmp_path / "commands").read_bytes() == commands


def test_lost_reply_after_retirement_keeps_prior_observations_distinct(tmp_path: Path) -> None:
    env, run = selected(tmp_path)
    repo = env.worktree
    client(repo, "progress")
    for ticket in ("api", "data"):
        client(repo, "merge", run, ticket)
    (tmp_path / "lose-create-reply").touch()
    client(repo, "progress", status=1)
    active = json.loads((tmp_path / "active.json").read_bytes())
    status = client(repo, "status")
    assert status["openshell"][run]["observed"] == 3
    assert status["openshell"][run]["pending_retirement"] == []
    assert status["unresolved_sandboxes"] == [active["name"]]
    report = text_status(repo)
    assert "Pending retirement  none" not in report
    assert "observed 3 sandboxes" in report and active["name"] in report


def test_damaged_worker_selections_keep_independent_activity_visible(tmp_path: Path) -> None:
    env, healthy = selected(tmp_path)
    repo = env.worktree
    client(repo, "progress")
    before = client(repo, "status")["openshell"][healthy]
    commands = (tmp_path / "commands").read_bytes()
    store = Store(env.database)
    damaged: dict[str, str] = {}
    for number, request in enumerate(
        (None, {"selection": {}}, {"selection": {"worker": None}}, {"selection": None}, ["bad"])
    ):
        run = str(number) * 64
        receipt = dict(stage="queued", status="queued", run=run)
        store.create_once(f"runs/{run}.json", json.dumps(receipt).encode())
        if request:
            store.create_once(f"requests/{run}.json", json.dumps(request).encode())
        sandbox = f"22a8880f-c503-4373-819b-e0350e07775{number}"
        store.observe(run, dict(kind="sandbox", name=f"aw-{number:016x}", sandbox=sandbox))
        damaged[run] = sandbox
    status = client(repo, "status")["openshell"]
    assert status[healthy] == before
    report = text_status(repo)
    for run, sandbox in damaged.items():
        assert status[run]["pending_retirement"] == [sandbox]
        assert "Invalid saved OpenShell worker selection" in status[run]["selection_error"]
        assert status[run]["selection_error"] in report and sandbox in report
    client(repo, "progress", status=1)
    for run in damaged:
        view = client(repo, "inspect", run)
        assert "submission" in view["blocker"].lower()
        assert not any(e["kind"] in ("claim", "dispatch") for e in view["attempts"])
    assert (tmp_path / "commands").read_bytes() == commands


def test_status_reports_unconfirmed_reservations_without_a_run_database(tmp_path: Path) -> None:
    repo = checkout(tmp_path / "candidate")
    state = paused(repo)
    reservation = Path(state["home"]).parent / "sandboxes" / "aw-8910abcdef012345"
    reservation.mkdir(parents=True)
    (reservation / "owner").write_text("a" * 32)
    assert "retirement uncertain" in client(repo, "stop", status=1)["error"]
    assert client(repo, "status")["unresolved_sandboxes"] == [reservation.name]
    assert reservation.name in text_status(repo)
