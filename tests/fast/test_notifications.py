"""Reconcile private run issues against a synthetic GitHub API."""

import pytest
from agentworks import notifications
from agentworks.contracts import JsonObject
from agentworks.github import Repository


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
