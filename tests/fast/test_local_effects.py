"""Synthetic notification recovery through the application and provider boundaries."""

import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path

import pytest
from agentworks import notifications
from agentworks.contracts import JsonObject
from agentworks.github import Repository

from tests.fast.test_local import checkout, local
from tests.fast.test_local_progress import wait_for
from tests.fast.test_local_run import client, paused
from tools.local import Environment
from tools.local_effects import Pending, Provider, prepare, recheck
from tools.local_run import Store


def test_recovery_does_not_reuse_an_issue_from_another_repository(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def read(path: str, *, pages: bool) -> list[JsonObject]:
        assert path == "repos/dev/agentworks-actions/issues?state=all" and pages
        return [
            dict(
                title="agentworks example",
                body="Co-authored with agentworks AI agents.\n\nlink",
                number=1,
                html_url="https://github.com/dev/other/issues/1",
                user=dict(login="github-actions[bot]"),
            )
        ]

    monkeypatch.setattr(notifications, "api", read)
    record: JsonObject = dict(run="example", url="link")
    notifications.open_run(Repository("dev"), record, first=False)
    assert "url" not in record["notification"]
    assert record["notification"]["uncertain"]


@pytest.fixture
def claimed(tmp_path: Path) -> Iterator[tuple[Environment, str]]:
    repo = checkout(tmp_path / "checkout")
    paused(repo)
    run = client(repo, "preview")["digest"]
    client(repo, "submit", "--approve", run)
    env = Environment(repo)
    store = Store(env.database)
    view = store.inspect(run)
    receipt = dict(
        run=run,
        stage="validate",
        status="running",
        execution="first",
        release=view["request"]["release"],
        delivery_enabled=True,
    )
    store.update(run, view["version"], receipt, dict(kind="claim", execution="first", ticket=""))
    with env.locked():
        yield env, run


def test_saved_notification_with_delayed_confirmation_is_never_posted_again(
    claimed: tuple[Environment, str],
) -> None:
    env, run = claimed
    provider = Provider(env, run)
    provider.fault("delay")
    with pytest.raises(Pending, match="reply"):
        prepare(env, run, "", "first")
    saved = provider.inspect()
    [issue] = saved["issues"]
    assert issue["execution"] == "first"
    assert issue["title"] == "agentworks " + run
    assert saved["attempts"] == ["first"]
    with pytest.raises(Pending, match="confirmation"):
        prepare(env, run, "", "first")
    provider.fault(None)
    prepare(env, run, "", "first")
    recheck(env, run, "", "first")
    assert provider.inspect() == saved
    assert Store(env.database).inspect(run)["observations"] == [
        dict(kind="notification", execution="first", url=issue["html_url"])
    ]


def test_conditional_creation_loses_the_race_without_overwriting_or_duplicating(
    claimed: tuple[Environment, str],
) -> None:
    env, run = claimed
    provider = Provider(env, run)
    contender = Provider(env, run)
    assert provider.read() == contender.read() == []
    prepare(env, run, "", "first")
    [issue] = provider.inspect()["issues"]
    contender.create(dict(title=issue["title"], body=issue["body"]), "stale")
    assert provider.inspect() == dict(attempts=["first", "stale"], issues=[issue])
    recheck(env, run, "", "first")


def test_a_removed_issue_cannot_be_recreated_or_reused(
    claimed: tuple[Environment, str],
) -> None:
    env, run = claimed
    provider = Provider(env, run)
    prepare(env, run, "", "first")
    recheck(env, run, "", "first")
    provider.remove()
    with pytest.raises(ValueError, match="changed"):
        recheck(env, run, "", "first")
    with pytest.raises(ValueError, match="changed"):
        prepare(env, run, "", "first")
    assert provider.inspect() == dict(attempts=["first"], issues=[])


def test_unrelated_owner_cannot_claim_credit_for_notification(
    claimed: tuple[Environment, str],
) -> None:
    env, run = claimed
    provider = Provider(env, run)
    provider.create(
        dict(
            title=f"agentworks {run}",
            body=f"Co-authored with agentworks AI agents.\n\nlocal://{env.identity}/runs/{run}",
        ),
        "stranger",
    )
    with pytest.raises(ValueError, match="owner"):
        prepare(env, run, "", "first")
    assert provider.inspect()["attempts"] == ["stranger"]
    assert not Store(env.database).inspect(run)["observations"]


def test_a_superseded_attempt_cannot_post_or_accept_a_late_result(
    claimed: tuple[Environment, str],
) -> None:
    env, run = claimed
    store = Store(env.database)
    view = store.inspect(run)
    store.update(
        run,
        view["version"],
        view["receipt"] | dict(execution="replacement"),
        dict(kind="claim", execution="replacement", ticket=""),
    )
    with pytest.raises(ValueError, match="superseded"):
        prepare(env, run, "", "first")
    assert Provider(env, run).inspect()["attempts"] == []
    prepare(env, run, "", "replacement")
    with pytest.raises(ValueError, match="superseded"):
        recheck(env, run, "", "first")
    assert Provider(env, run).inspect()["attempts"] == ["replacement"]


def test_repeat_after_confirmed_absence_requires_current_authority(
    claimed: tuple[Environment, str],
) -> None:
    env, run = claimed
    provider = Provider(env, run)
    provider.fault("drop")
    with pytest.raises(Pending, match="reply"):
        prepare(env, run, "", "first")
    assert provider.inspect() == dict(attempts=["first"], issues=[])
    provider.fault(None)
    path = env.source / "plan.md"
    original = path.read_bytes()
    path.write_text("changed")
    with pytest.raises(ValueError, match="changed"):
        prepare(env, run, "", "first")
    assert provider.inspect() == dict(attempts=["first"], issues=[])
    path.write_bytes(original)
    prepare(env, run, "", "first")
    assert provider.inspect()["attempts"] == ["first", "first"]
    assert len(provider.inspect()["issues"]) == 1


@pytest.mark.parametrize("change", [dict(title="other"), dict(body="altered")])
def test_conflicting_content_stops_without_a_second_write(
    claimed: tuple[Environment, str], change: JsonObject
) -> None:
    env, run = claimed
    provider = Provider(env, run)
    provider.create(
        dict(
            title=f"agentworks {run}",
            body=f"Co-authored with agentworks AI agents.\n\nlocal://{env.identity}/runs/{run}",
        )
        | change,
        "first",
    )
    with pytest.raises(ValueError, match="uncertain"):
        prepare(env, run, "", "first")
    assert provider.inspect()["attempts"] == ["first"]


def test_hosted_recovery_after_lost_reply_requires_one_exact_issue(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    attempts: list[object] = []
    rows: list[JsonObject] = []

    def request(
        path: str, method: str = "GET", body: object = None, *, pages: bool = False
    ) -> list[JsonObject]:
        if method == "POST":
            attempts.append(body)
            raise RuntimeError("Lost reply")
        assert pages
        return rows

    monkeypatch.setattr(notifications, "api", request)
    record: JsonObject = dict(run="example", url="link")
    repo = Repository("dev")
    notifications.open_run(repo, record, first=True)
    assert record["notification"]["uncertain"]
    expected = dict(
        title="agentworks example", body="Co-authored with agentworks AI agents.\n\nlink"
    )
    exact: JsonObject = dict(
        expected,
        number=1,
        html_url="https://github.com/dev/agentworks-actions/issues/1",
        user=dict(login="github-actions[bot]"),
    )
    for conflict in ([exact, exact], [exact | dict(user=dict(login="dev"))]):
        rows = conflict
        notifications.open_run(repo, record, first=False)
        assert "url" not in record["notification"]
    rows = [exact]
    notifications.open_run(repo, record, first=False)
    assert record["notification"] == dict(number=1, url=exact["html_url"])
    assert attempts == [expected]


@pytest.fixture
def submitted(tmp_path: Path) -> tuple[Environment, str]:
    repo = checkout(tmp_path / "checkout")
    paused(repo)
    run = client(repo, "preview")["digest"]
    client(repo, "submit", "--approve", run)
    return Environment(repo), run


def test_progress_waits_for_confirmation_then_dispatches_once(
    submitted: tuple[Environment, str],
) -> None:
    env, run = submitted
    repo = env.worktree
    provider = Provider(env, run)
    provider.fault("delay")
    local(repo, "progress")
    saved = client(repo, "inspect", run)
    owner = saved["receipt"]["execution"]
    assert "confirmation" in saved["blocker"]
    assert not saved["observations"]
    assert provider.inspect()["attempts"] == [owner]
    local(repo, "progress")
    assert client(repo, "inspect", run) == saved
    provider.fault(None)
    local(repo, "progress")
    finished = client(repo, "inspect", run)
    assert finished["receipt"]["stage"] == "delivery"
    assert [
        e["execution"]
        for e in finished["observations"]
        if e.get("ticket") == "" and e["kind"] == "start"
    ] == [owner]
    assert provider.inspect()["attempts"] == [owner]


def test_revoke_after_lost_write_reconciles_without_further_protected_actions(
    submitted: tuple[Environment, str],
) -> None:
    env, run = submitted
    repo = env.worktree
    provider = Provider(env, run)
    provider.fault("delay")
    local(repo, "progress")
    before = client(repo, "inspect", run)
    owner = before["receipt"]["execution"]
    assert provider.inspect()["attempts"] == [owner] and not before["observations"]
    Store(env.database).observe(run, dict(kind="revoked"))
    provider.fault(None)
    local(repo, "progress")
    saved = client(repo, "inspect", run)
    assert "revoked" in saved["blocker"]
    assert saved["attempts"] == before["attempts"]
    assert [e["kind"] for e in saved["observations"]] == ["revoked", "notification"]
    assert saved["observations"][-1]["execution"] == owner
    assert provider.inspect()["attempts"] == [owner]


def test_removal_after_confirmation_fails_the_run_before_launch(
    submitted: tuple[Environment, str],
) -> None:
    env, run = submitted
    repo = env.worktree
    provider = Provider(env, run)
    provider.fault("remove-after-read")
    local(repo, "progress")
    saved = client(repo, "inspect", run)
    owner = saved["receipt"]["execution"]
    assert saved["receipt"]["status"] == "failed" and "changed" in saved["blocker"]
    assert [e["kind"] for e in saved["observations"]] == ["notification"]
    assert provider.inspect() == dict(attempts=[owner], issues=[])
    assert not any(e["kind"] in ("dispatch", "accepted") for e in saved["attempts"])


@pytest.mark.parametrize("change", ["remove", "supersede-and-revoke"])
def test_changes_after_last_launch_read_prevent_acceptance(
    submitted: tuple[Environment, str],
    change: str,
) -> None:
    env, run = submitted
    repo = env.worktree
    store = Store(env.database)
    provider = Provider(env, run)
    hold = env.root / "hold-worker"
    hold.touch()
    with subprocess.Popen(
        [sys.executable, "-ISB", repo / "bin/agentworks", "local", "progress"], env={}
    ) as check:
        try:
            active = wait_for(repo, run, "start")
            owner = active["receipt"]["execution"]
            if change == "remove":
                provider.remove()
            else:
                store.update(
                    run,
                    active["version"],
                    active["receipt"] | dict(execution="other"),
                    dict(kind="claim", ticket="", execution="other"),
                )
                store.observe(run, dict(kind="revoked"))
            before = store.inspect(run)
        finally:
            hold.unlink()
        assert check.wait(timeout=4) == 0
    saved = client(repo, "inspect", run)
    assert [e["kind"] for e in saved["observations"] if e.get("ticket") == ""] == ["start", "exit"]
    assert not any(e["kind"] == "accepted" for e in saved["attempts"])
    assert provider.inspect()["attempts"] == [owner]
    if change == "remove":
        assert saved["receipt"]["status"] == "failed"
        assert provider.inspect()["issues"] == []
    else:
        assert saved["receipt"] == before["receipt"]
        assert saved["attempts"] == before["attempts"]
        assert "revoked" in saved["blocker"]


def test_replacement_reuses_the_original_owner_even_after_lost_reply(
    claimed: tuple[Environment, str],
) -> None:
    env, run = claimed
    store = Store(env.database)
    provider = Provider(env, run)
    provider.fault("delay")
    with pytest.raises(Pending):
        prepare(env, run, "", "first")
    view = store.inspect(run)
    store.update(
        run,
        view["version"],
        view["receipt"] | dict(execution="replacement"),
        dict(kind="claim", execution="replacement", ticket=""),
    )
    provider.fault(None)
    prepare(env, run, "", "replacement")
    recheck(env, run, "", "replacement")
    assert provider.inspect()["attempts"] == ["first"]
    [notice] = store.inspect(run)["observations"]
    assert notice["execution"] == "first"
    assert store.inspect(run)["receipt"]["execution"] == "replacement"


def test_a_receipt_without_the_matching_claim_cannot_create_a_notification(
    claimed: tuple[Environment, str],
) -> None:
    env, run = claimed
    store = Store(env.database)
    view = store.inspect(run)
    store.update(
        run,
        view["version"],
        view["receipt"] | dict(execution="unclaimed"),
        dict(kind="edited"),
    )
    with pytest.raises(ValueError, match="superseded"):
        prepare(env, run, "", "unclaimed")
    assert Provider(env, run).inspect()["attempts"] == []
