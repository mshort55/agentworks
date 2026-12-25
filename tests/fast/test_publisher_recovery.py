"""Recover interrupted Actions publishers against synthetic GitHub and OpenShell CLIs."""

import base64
import json
import subprocess
from collections.abc import Sequence
from copy import deepcopy
from pathlib import Path
from typing import cast

import pytest
from agentworks import delivery, gateway
from agentworks.contracts import Config, JsonObject
from agentworks.github import Repository

EXECUTION = "1" * 32
PUBLISHER = "aw-0123456789abcdef"
MARKER = "a" * 32
INDEX = f"sandboxes/publishers/{EXECUTION}.json"
RESERVATIONS = f"sandboxes/executions/{EXECUTION}.json"


class Commands:
    """Read-only Actions records and one previously observed publisher."""

    def __init__(self) -> None:
        self.status = "in_progress"
        self.files: JsonObject = {
            INDEX: PUBLISHER,
            RESERVATIONS: [PUBLISHER],
            f"sandboxes/{PUBLISHER}.json": dict(
                installation="local",
                gateway_id="g",
                workspace="w",
                workspace_id="1",
                image="image",
                name=PUBLISHER,
                execution=EXECUTION,
                role="publisher",
                marker=MARKER,
                attempted=True,
                id="old",
            ),
        }
        self.blocked = True
        self.present = True
        self.events: list[str] = []

    def __call__(self, args: Sequence[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
        def response(data: object) -> subprocess.CompletedProcess[str]:
            return subprocess.CompletedProcess(args, 0, json.dumps(data), "")

        if args[:2] == ["gh", "api"]:
            assert args[3:] == ["-X", "GET"]
            prefix = "repos/dev/agentworks-actions/"
            assert args[2].startswith(prefix)
            path = args[2].removeprefix(prefix)
            if path == "actions/runs/12/attempts/1":
                self.events.append(self.status)
                return response(dict(status=self.status))
            assert path.startswith("contents/sandboxes/")
            key = path.removeprefix("contents/")
            if key not in self.files:
                return subprocess.CompletedProcess(args, 1, "", "(HTTP 404)")
            content = base64.b64encode(json.dumps(self.files[key]).encode()).decode()
            return response(dict(content=content, sha="version"))

        assert args[args.index("sandbox") - 1] == "openshell"
        operation, *tail = args[args.index("sandbox") + 1 :]
        self.events.append(operation)
        if operation == "list":
            rows = [dict(name=PUBLISHER, workspace="w")] if self.present else []
            return response(dict(sandboxes=rows, next_page_token=""))
        assert tail[0] == PUBLISHER
        if operation == "delete":
            if not self.blocked:
                self.present = False
            return response({})
        assert operation == "get"
        if not self.present:
            return subprocess.CompletedProcess(args, 1, "", "not found")
        return response(
            dict(name=PUBLISHER, workspace="w", annotations=dict(agentworks=MARKER), id="old")
        )


@pytest.fixture
def workspace(tmp_path: Path) -> gateway.Workspace:
    config = cast(
        Config,
        dict(
            owner="dev",
            installation="local",
            gateway_id="g",
            workspace="w",
            workspace_id="1",
            image="image",
            gateway="private",
            client_id="id",
            issuer="issuer",
        ),
    )
    cache = tmp_path / "openshell/gateways/private/oidc_token.json"
    cache.parent.mkdir(parents=True)
    cache.write_text(
        json.dumps(
            dict(client_credentials=True, client_id="id", issuer="issuer", expires_at=4102444800)
        )
    )
    env = dict(
        HOME=str(tmp_path),
        PATH=str(tmp_path),
        XDG_CONFIG_HOME=str(tmp_path),
        XDG_CACHE_HOME=str(tmp_path),
        XDG_DATA_HOME=str(tmp_path),
        OPENSHELL_NO_BROWSER="1",
        PYTHONDONTWRITEBYTECODE="1",
    )
    return gateway.Workspace(["openshell"], env, config)


@pytest.fixture
def commands(monkeypatch: pytest.MonkeyPatch) -> Commands:
    commands = Commands()
    monkeypatch.delenv("GITHUB_EVENT_NAME", raising=False)
    monkeypatch.setattr(subprocess, "run", commands)
    return commands


@pytest.mark.parametrize("stage", ["draft", "review-post", "publish-fix"])
def test_automatic_recovery_retires_previous_publisher(
    stage: str, workspace: gateway.Workspace, commands: Commands
) -> None:
    repo = Repository("dev")
    record: JsonObject = dict(
        status="running", execution=EXECUTION, attempt="12/attempts/1", stage=stage
    )
    if stage == "publish-fix":
        record.update(stage="checks", checks=dict(task="publish-fix", pending={}))
    reply = f"sandboxes/replies/{EXECUTION}.json"
    if stage != "draft":
        commands.files[reply] = dict(execution=EXECUTION, status="not-started")
    original = deepcopy(record)
    assert not delivery.reconcile_attempt(repo, workspace, record)
    assert commands.events == ["in_progress"]
    assert record == original

    commands.status = "completed"
    commands.events.clear()
    if stage != "draft":
        reservation = commands.files.pop(reply)
        with pytest.raises(ValueError, match="Restore the reply reservation"):
            delivery.reconcile_attempt(repo, workspace, record)
        assert commands.events == ["completed"]
        commands.files[reply] = reservation
        commands.events.clear()

    with pytest.raises(ValueError, match="Verify the worker ID"):
        delivery.reconcile_attempt(repo, workspace, record)
    assert commands.events == ["completed", "get", "delete", "get"]
    assert commands.present and record == original

    commands.events.clear()
    commands.blocked = False
    assert delivery.reconcile_attempt(repo, workspace, record)
    assert commands.events == ["completed", "get", "delete", "get", "list"]
    assert not commands.present


def test_queued_run_retires_the_publisher_from_the_matching_prior_execution(
    workspace: gateway.Workspace, commands: Commands
) -> None:
    repo = Repository("dev")
    commands.status = "completed"
    node: JsonObject = dict(
        execution=EXECUTION,
        attempt="12/attempts/1",
        status="queued",
        stage="checks",
        history=[
            dict(started=EXECUTION, stage="draft"),
            dict(started="2" * 32, stage="verify"),
        ],
    )
    started = deepcopy(commands.files)
    commands.files[INDEX] = dict(execution=EXECUTION, status="not-started")
    commands.files[f"sandboxes/{PUBLISHER}.json"].update(attempted=False, id=None)
    assert delivery.reconcile_attempt(repo, workspace, node)
    assert commands.events == ["completed"]

    commands.files = started
    commands.blocked = False
    commands.events.clear()
    assert delivery.reconcile_attempt(repo, workspace, node)
    assert commands.events.count("delete") == 1 and not commands.present

    # A publisher claim can predate the separate publisher index.
    del commands.files[INDEX]
    commands.present = True
    commands.events.clear()
    assert delivery.reconcile_attempt(repo, workspace, node)
    assert commands.events.count("delete") == 1 and not commands.present

    del commands.files[RESERVATIONS]
    commands.events.clear()
    with pytest.raises(ValueError, match="Restore the publisher reservation"):
        delivery.reconcile_attempt(repo, workspace, node)
    assert commands.events == ["completed"]


def test_prelaunch_record_cannot_authorize_a_different_execution(
    workspace: gateway.Workspace, commands: Commands
) -> None:
    commands.status = "completed"
    commands.files = {INDEX: dict(execution="2" * 32, status="not-started")}
    node = dict(execution=EXECUTION, attempt="12/attempts/1", status="running", stage="draft")
    with pytest.raises(ValueError, match="Restore the publisher reservation"):
        delivery.reconcile_attempt(Repository("dev"), workspace, node)
    assert commands.events == ["completed"]
