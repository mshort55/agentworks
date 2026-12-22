"""Observe both merge orders and replay each watch before dispatching UI."""

import json
from pathlib import Path
from unittest.mock import Mock, patch

import agentworks
import pytest
from agentworks import controls, gateway, github, release, watchers
from agentworks.contracts import JsonObject, load_record
from agentworks.github import Repository

# The release copies the shared Guided helpers into the automation package.
guided = Path(__file__).parents[2] / "skills/agentworks-guided"
with patch.object(agentworks, "__path__", [*agentworks.__path__, str(guided)]):
    from agentworks import checks, portfolio

PATH = "runs/example.json"
TARGET = "team/app"


class Interrupted(Exception):
    """Stop the synthetic coordinator at a committed state."""


class Actions(Repository):
    stop_after: str | None = None

    def __init__(self, issues: JsonObject) -> None:
        super().__init__("dev")
        self.data = json.dumps(dict(stage="delivery", issues=issues)).encode()
        self.version = 0

    def read(self, path: str) -> tuple[bytes, str]:
        assert path == PATH
        return self.data, str(self.version)

    def put(self, path: str, data: bytes, sha: str | bytes | None = None) -> str:
        assert (path, sha) == (PATH, str(self.version))
        self.data = data
        self.version += 1
        node = self.ui()
        if (
            node["stage"] == self.stop_after
            and node["status"] == "queued"
            and all("merge" in gate for gate in node["gates"].values())
        ):
            self.stop_after = None
            raise Interrupted
        return str(self.version)

    def ui(self) -> JsonObject:
        return load_record(self.data)["issues"]["ui"]


@pytest.mark.parametrize("stop_after", [None, "prerequisite", "implement", "changed-after-claim"])
@pytest.mark.parametrize(
    "order", [("api", "data"), ("data", "api")], ids=["api-first", "data-first"]
)
def test_dispatch_once_after_both_merges(
    order: tuple[str, str], stop_after: str | None, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("GITHUB_RUN_ID", "1")
    monkeypatch.setenv("GITHUB_RUN_ATTEMPT", "1")
    bundle = {"worker": b"synthetic"}
    issues: JsonObject = {}
    replies: dict[str, JsonObject] = {"user": {"login": "dev"}}
    pulls: dict[str, JsonObject] = {}
    for number, name in enumerate(("api", "data"), 1):
        url = f"https://github.com/{TARGET}/pull/{number}"
        issues[name] = dict(
            item=dict(target=TARGET, base="main"),
            revision="1",
            stage="checks",
            status="waiting",
            github="dev",
            draft=dict(pr=url, destination=TARGET, base="main"),
        )
        pulls[name] = dict(
            html_url=url,
            base=dict(repo=dict(full_name=TARGET), ref="main"),
            state="open",
            merged=False,
        )
        replies[f"repos/{TARGET}/pulls/{number}"] = pulls[name]
    issues["ui"] = dict(
        run="example",
        revision="1",
        release=release.pin(bundle),
        url="https://run.invalid",
        stage="prerequisite",
        status="queued",
        sandbox="test",
        github="dev",
        history=[],
        recovery=False,
        issue=dict(key="TEST-3", visibility="private"),
        destinations={TARGET: dict(visibility="private")},
        linked={"links_verified": True},
        item=dict(id="ui", target=TARGET, type="Task", depends_on=["merge:api", "merge:data"]),
    )
    repo = Actions(issues)
    repo.stop_after = stop_after
    dispatches: list[str] = []

    def execute(workspace: object, task: JsonObject, files: object, *, retained: object) -> bytes:
        claim = repo.ui()
        assert claim["status"] == "running" and claim["execution"] == task["execution"]
        assert task["item"]["id"] == "ui"
        dispatches.append(task["stage"])
        reply = {key: task[key] for key in ("run", "revision", "execution", "stage")}
        reply.update(
            outcome="wait",
            evidence=dict(reason="Pause", needed="Clarification", affected=["TEST-3"]),
        )
        return json.dumps(reply).encode()

    def before_launch(*args: object) -> None:
        if stop_after == "changed-after-claim":
            assert repo.ui()["status"] == "running"
            pulls["data"]["merge_commit_sha"] = "f" * 40

    config = Mock()
    config.__getitem__ = Mock(return_value="synthetic")
    with (
        patch.multiple(
            gateway,
            connect=Mock(),
            inspect=Mock(),
            inside=Mock(return_value=[]),
            confirm_stopped=before_launch,
            execute=execute,
        ),
        patch.object(github, "api", side_effect=AssertionError("Unexpected GitHub request")),
        patch.object(release, "bundle", return_value=bundle),
        patch.object(watchers, "schedule"),
        patch.object(controls, "snapshot", return_value={}),
        patch.object(checks.Source, "api", side_effect=replies.__getitem__),
    ):
        portfolio.advance(repo, PATH, config, {}, target="ui")
        assert not dispatches
        targets = {w["portfolio_id"]: w for w in watchers.targets(load_record(repo.data))}
        for index, name in enumerate(order, 1):
            portfolio.check_watch(repo, PATH, config, targets[name], {})
            assert not dispatches
            pulls[name].update(state="closed", merged=True, merge_commit_sha=str(index) * 40)
            expected = [] if index == 1 else ["implement"]
            if index == 2 and stop_after == "changed-after-claim":
                portfolio.check_watch(repo, PATH, config, targets[name], {})
                assert not dispatches
                assert repo.ui()["status"] == "failed"
                assert "Inspect" in repo.ui()["error"]
                return
            if index == 2 and stop_after:
                with pytest.raises(Interrupted):
                    portfolio.check_watch(repo, PATH, config, targets[name], {})
                assert not dispatches
                [watch] = watchers.targets(load_record(repo.data))
                other = "data" if watch["portfolio_id"] == "api" else "api"
                with (
                    patch.dict(pulls[other], merge_commit_sha="c" * 40),
                    pytest.raises(ValueError, match="prerequisite"),
                ):
                    portfolio.check_watch(repo, PATH, config, watch, {})
                assert not dispatches and not repo.ui()["history"]
                portfolio.check_watch(repo, PATH, config, watch, {})
                assert dispatches == expected
            for _ in range(2):
                portfolio.check_watch(repo, PATH, config, targets[name], {})
                assert dispatches == expected
                portfolio.advance(repo, PATH, config, {}, target="ui")
                assert dispatches == expected
                assert sum("started" in event for event in repo.ui()["history"]) == len(expected)
        assert repo.ui()["status"] == "waiting"
