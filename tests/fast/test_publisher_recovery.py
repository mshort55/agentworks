"""Stop the Actions coordinator after a publisher starts, leaving its claim running."""

import json
from pathlib import Path
from typing import cast
from unittest.mock import Mock, patch

import agentworks
import pytest
from agentworks import delivery, gateway, ownership, release, review
from agentworks.contracts import Config, JsonObject, load_record
from agentworks.github import Repository

# As in the installed runtime, make the Guided helpers available to checks.
guided = Path(__file__).parents[2] / "skills/agentworks-guided"
with patch.object(agentworks, "__path__", [*agentworks.__path__, str(guided)]):
    from agentworks import checks

PATH = "runs/fixture.json"


class Stopped(Exception):
    """Simulated loss of the coordinator without worker cleanup."""


class Actions(Repository):
    def __init__(self) -> None:
        super().__init__("dev")
        self.files: dict[str, tuple[bytes, str]] = {}
        self.events: list[str] = []

    def read(self, path: str) -> tuple[bytes | None, str | None]:
        return self.files.get(path, (None, None))

    def put(self, path: str, data: bytes, sha: str | bytes | None = None) -> str:
        previous, version = self.read(path)
        assert sha == version
        token = str(int(version or "0") + 1)
        self.files[path] = data, token
        if (
            path == PATH
            and previous
            and load_record(data)["execution"] != load_record(previous)["execution"]
        ):
            self.events.append("claim")
        return token

    def run(self) -> JsonObject:
        return load_record(self.read(PATH)[0])


@pytest.mark.parametrize("stage", ["draft", "review-post", "publish-fix"])
def test_automatic_recovery_retires_previous_publisher(
    stage: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("GITHUB_RUN_ID", "1")
    monkeypatch.setenv("GITHUB_RUN_ATTEMPT", "1")
    config = cast(
        Config,
        dict(
            owner="dev",
            installation="local",
            gateway_id="g",
            workspace="w",
            workspace_id="1",
            image="image",
        ),
    )
    bundle = {"worker": b"synthetic"}
    workspace = gateway.Workspace([], {}, config)
    repo = Actions()
    record = dict(
        run="fixture",
        url="https://run.invalid",
        release=release.pin(bundle),
        status="queued",
        stage="checks" if stage == "publish-fix" else stage,
        execution="0" * 32,
        history=[],
        recovery=False,
        item=dict(key="TEST-1", type="Task", target="team/app"),
        sandbox="coding",
        verification={},
        draft=dict(destination="team/app", pr="https://github.com/team/app/pull/1"),
        review_sandbox="review",
        checks=dict(sandbox="fix", pending={}),
    )
    repo.put(PATH, json.dumps(record).encode())
    advance = {
        "draft": delivery.advance,
        "review-post": review.advance,
        "publish-fix": checks.advance,
    }[stage]
    publishers: list[str] = []

    def launch(
        workspace: gateway.Workspace, task: JsonObject, *args: object, **kwargs: object
    ) -> bytes:
        assert task["stage"] == stage and task["execution"] == repo.run()["execution"]
        name = ownership.reserve(workspace, task["execution"], "publisher")
        ownership.start(workspace, name)
        publishers.append(name)
        repo.events.append("launch")
        raise Stopped

    def remove(workspace: gateway.Workspace, name: str) -> None:
        if name in publishers:
            assert name == publishers[0]
            repo.events.append("remove")
            if blocked:
                raise ValueError("Could not delete publisher")

    attempt = Mock(return_value={"status": "in_progress"})
    with (
        patch.object(ownership, "Repository", return_value=repo),
        patch.object(release, "bundle", return_value=bundle),
        patch.object(delivery, "api", attempt),
        patch.object(review, "api", attempt),
        patch.object(delivery, "confirm_checkout"),
        patch.object(checks, "Source"),
        patch.object(gateway, "create"),
        patch.multiple(
            gateway,
            connect=Mock(return_value=workspace),
            exists=Mock(return_value=True),
            remove=remove,
            confirm_stopped=Mock(),
            probe=Mock(return_value={}),
            inside=Mock(),
            verify_claim=Mock(),
            execute=launch,
        ),
    ):
        blocked = True
        with pytest.raises(Stopped):
            advance(repo, PATH, config, {})
        original = repo.run()
        assert original["status"] == "running"
        assert repo.events == ["claim", "launch"]
        repo.events.clear()

        monkeypatch.setenv("GITHUB_RUN_ATTEMPT", "2")
        advance(repo, PATH, config, {})
        assert repo.run() == original and not repo.events

        attempt.return_value = {"status": "completed"}
        with pytest.raises(ValueError, match="Could not delete publisher"):
            advance(repo, PATH, config, {})
        assert repo.run() == original and repo.events == ["remove"]

        blocked = False
        monkeypatch.setenv("GITHUB_RUN_ATTEMPT", "3")
        with pytest.raises(Stopped):
            advance(repo, PATH, config, {})
        assert repo.events == ["remove", "remove", "claim", "launch"]
        assert repo.run()["execution"] != original["execution"]
        assert repo.run()["recovery"] and len(set(publishers)) == 2


def test_queued_run_retires_the_publisher_from_the_matching_prior_execution() -> None:
    repo = Actions()
    execution = "1" * 32
    config = cast(
        Config,
        dict(
            owner="dev",
            installation="local",
            gateway_id="g",
            workspace="w",
            workspace_id="1",
            image="image",
        ),
    )
    workspace = gateway.Workspace([], {}, config)
    node = dict(
        execution=execution,
        status="queued",
        stage="checks",
        history=[
            dict(started=execution, stage="draft"),
            dict(started="2" * 32, stage="verify"),
        ],
    )
    key = ownership.index(execution, publisher=True)
    with patch.object(ownership, "Repository", return_value=repo):
        ownership.prepare_publisher(config, execution, "draft")
        name = ownership.reserve(workspace, execution, "publisher")
        assert ownership.publisher_to_retire(config, node) is None
        ownership.start(workspace, name)
        assert ownership.publisher_to_retire(config, node) == name

        # A publisher claim can predate the separate publisher index.
        del repo.files[key]
        assert ownership.publisher_to_retire(config, node) == name
        del repo.files[ownership.index(execution)]
        with pytest.raises(ValueError, match="Restore the publisher reservation"):
            ownership.publisher_to_retire(config, node)


def test_prelaunch_record_cannot_authorize_a_different_execution() -> None:
    repo = Actions()
    config = cast(Config, dict(owner="dev"))
    execution = "1" * 32
    node = dict(execution=execution, status="running", stage="draft")
    key = ownership.index(execution, publisher=True)
    repo.put(key, ownership.prelaunch("2" * 32))
    before = repo.files.copy()
    with (
        patch.object(ownership, "Repository", return_value=repo),
        pytest.raises(ValueError, match="Restore the publisher reservation"),
    ):
        ownership.publisher_to_retire(config, node)
    assert repo.files == before
