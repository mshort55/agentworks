"""Reassign a saved issue between the initial read and a stale assignment request."""

import io
import json
import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path

import pytest
from agentworks import jira_gate
from agentworks.contracts import JsonObject


@pytest.fixture
def server(monkeypatch: pytest.MonkeyPatch) -> Iterator[subprocess.Popen[str]]:
    home = Path.home()
    (home / "mode").write_text("ordinary")
    monkeypatch.setenv("JIRA_EMAIL", "dev@example.test")
    server_env = dict(
        HOME=str(home),
        JIRA_SERVER_URL="https://jira.invalid",
        JIRA_API_TOKEN="openshell:resolve:dummy",
    )
    with subprocess.Popen(
        [sys.executable, "-IB", Path(__file__).with_name("assignment_service.py")],
        cwd=home,
        env=server_env,
        text=True,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
    ) as server:
        yield server
    assert server.returncode == 0


@pytest.mark.parametrize("reassigned", [False, True], ids=["available", "teammate"])
def test_jira_assignment(
    reassigned: bool,
    server: subprocess.Popen[str],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    home = Path.home()
    bug: JsonObject = dict(
        key="ENG-42",
        project="ENG",
        type="Bug",
        assignee=None,
        links=[],
        parent=None,
        points=5,
        activity="Quality",
        visibility="90001",
        priority="Normal",
    )
    permission = dict(
        project="ENG",
        key="ENG-42",
        parent=None,
        site="https://jira.invalid",
        operation="jira",
        recipient="developer",
        security_level="Internal",
        reference=None,
        expected=dict(type="Bug", visibility="90001"),
        tools=["update_issue"],
    )
    record = home / "jira.json"
    record.write_text(json.dumps(bug))
    assert jira_gate.issue(server, permission, "ENG-42")["assignee"] is None
    if reassigned:
        record.write_text(json.dumps(dict(bug, assignee="teammate")))
    args = dict(issue_key="ENG-42", assignee="developer")
    request = dict(
        jsonrpc="2.0",
        id=9,
        method="tools/call",
        params=dict(name="update_issue", arguments=args),
    )
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(request) + "\n"))
    jira_gate.proxy(server, dict(tools=["update_issue"], permission=permission))
    reply = json.loads(capsys.readouterr().out)
    expected = dict(bug, assignee="teammate" if reassigned else "developer")
    assert json.loads(record.read_bytes()) == expected
    calls = (home / "calls").read_text().splitlines()
    assert calls == ["get_issue", "get_issue"] + (
        [] if reassigned else ["search_users", "update_issue"]
    )
    if reassigned:
        assert reply["error"]["code"] == -32602
    else:
        assert "result" in reply
    assert jira_gate.verify(server, permission, expected)


@pytest.mark.parametrize("mode", ["ordinary", "lost-create"])
def test_verified_creation_preserves_transfer_without_a_second_write(
    mode: str,
    server: subprocess.Popen[str],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    home = Path.home()
    (home / "mode").write_text(mode)
    permission = dict(
        project="ENG",
        key=None,
        parent=None,
        site="https://jira.invalid",
        operation="jira",
        recipient="developer",
        security_level="Internal",
        reference="agentworks-42",
        disclosure="Disclosure",
        expected=dict(type="Bug", title="Pagination", visibility="90001"),
        tools=["create_issue"],
    )
    args = dict(
        project_key="ENG",
        issue_type="Bug",
        summary="Pagination",
        description="Disclosure\nagentworks-42",
        priority="Normal",
        security_level="Internal",
        assignee="developer",
        activity_type="Quality",
        story_points=5,
    )
    requests = [
        dict(
            jsonrpc="2.0",
            id=n,
            method="tools/call",
            params=dict(name="create_issue", arguments=args),
        )
        for n in (1, 2)
    ]
    monkeypatch.setattr(sys, "stdin", io.StringIO("\n".join(map(json.dumps, requests))))
    jira_gate.proxy(server, dict(tools=["create_issue"], permission=permission))
    creation, retry = map(json.loads, capsys.readouterr().out.splitlines())
    assert (home / "calls").read_text().splitlines() == ["search_users", "create_issue"]
    if mode == "lost-create":
        assert creation["result"]["isError"]
    else:
        assert json.loads(creation["result"]["content"][0]["text"]) == {"key": "ENG-42"}
    assert retry["error"]["code"] == -32602
    assert json.loads((home / "create").read_bytes())["assignee"] == "tenant:developer"
    record = home / "jira.json"
    saved = json.loads(record.read_bytes())
    assert saved["assignee"] == "developer"
    changed = dict(saved, assignee="teammate")
    record.write_text(json.dumps(changed))
    assert jira_gate.verify(server, permission, changed)
    with pytest.raises(ValueError):
        jira_gate.verify(server, permission, saved)
