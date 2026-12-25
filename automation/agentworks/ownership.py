"""Private sandbox reservations survive a lost CLI reply or an interrupted job."""

from __future__ import annotations

import json
import re
import secrets
from typing import TYPE_CHECKING

from .contracts import is_object
from .github import Repository
from .intake import strings

if TYPE_CHECKING:
    from .contracts import Config, JsonObject
    from .gateway import Workspace


def scope(config: Config) -> JsonObject:
    return {
        key: config[key]
        for key in ("installation", "gateway_id", "workspace", "workspace_id", "image")
    }


def valid_id(value: object) -> bool | re.Match[str] | None:
    return isinstance(value, str) and re.fullmatch("[a-zA-Z0-9_.-]{1,128}", value)


def path(name: object) -> str:
    if not isinstance(name, str) or not re.fullmatch("aw-[a-f0-9]{16}", name):
        raise ValueError("Invalid sandbox name")
    return f"sandboxes/{name}.json"


def index(execution: object, *, publisher: bool = False) -> str:
    if not isinstance(execution, str) or not re.fullmatch("[a-f0-9]{32}", execution):
        raise ValueError("Invalid sandbox execution")
    directory = "publishers" if publisher else "executions"
    return f"sandboxes/{directory}/{execution}.json"


PUBLISHING = ("draft", "review-post", "publish-fix")
RESTORE_PUBLISHER = "Restore the publisher reservation and sandbox index before Retry."


def prelaunch(execution: str) -> bytes:
    return json.dumps(dict(execution=execution, status="not-started")).encode()


def prepare_publisher(config: Config, execution: str, stage: str) -> None:
    """Record that no publisher has started before saving a running claim."""
    if stage in PUBLISHING:
        Repository(config["owner"]).put(index(execution, publisher=True), prelaunch(execution))


def reserve(workspace: Workspace, execution: str, role: str) -> str:
    """Claim a fresh DNS label and index it before any gateway mutation."""
    repo = Repository(workspace.config["owner"])
    name = "aw-" + secrets.token_hex(8)
    record = dict(
        scope(workspace.config),
        name=name,
        execution=execution,
        role=role,
        marker=secrets.token_hex(16),
        attempted=False,
        id=None,
    )
    raw, sha = repo.read(index(execution))
    names = json.loads(raw or "[]")
    # An existing name or a concurrent index change must abort this launch.
    repo.put(path(name), json.dumps(record).encode())
    repo.put(index(execution), json.dumps(names + [name]).encode(), sha)
    return name


def read(repo: Repository, config: Config, name: str) -> tuple[JsonObject, str]:
    raw, sha = repo.read(path(name))
    saved = json.loads(raw or "{}")
    if (
        sha is None
        or not is_object(saved)
        or saved.get("name") != name
        or any(saved.get(k) != v for k, v in scope(config).items())
        or not isinstance(saved.get("marker"), str)
        or not re.fullmatch("[a-f0-9]{32}", saved["marker"])
        or type(saved.get("attempted")) is not bool
        or "id" not in saved
        or (saved["id"] is not None and (not saved["attempted"] or not valid_id(saved["id"])))
    ):
        raise ValueError("Cannot verify sandbox reservation")
    return saved, sha


def lookup(workspace: Workspace, name: str) -> JsonObject:
    return read(Repository(workspace.config["owner"]), workspace.config, name)[0]


def reservations(config: Config, execution: str) -> list[JsonObject]:
    repo = Repository(config["owner"])
    raw, _ = repo.read(index(execution))
    if raw is None:
        return []  # An execution can fail before its first reservation.
    names = json.loads(raw)
    if not strings(names) or not names:
        raise ValueError("Cannot verify sandbox index")
    records = [read(repo, config, name)[0] for name in names]
    if any(record["execution"] != execution for record in records):
        raise ValueError("Cannot verify sandbox execution")
    return records


def publication(node: JsonObject) -> bool:
    stage = node["stage"]
    if stage == "checks":
        stage = node.get("checks", {}).get("task")
    # A queued node can already name the next stage while retaining the prior execution.
    if node.get("status") == "queued":
        for entry in reversed(node.get("history", [])):
            if entry.get("started") == node["execution"]:
                return entry.get("stage", stage) in PUBLISHING
    return stage in PUBLISHING


def attempted_publisher(claim: JsonObject) -> bool:
    return claim["role"] == "publisher" and claim["attempted"]


def for_retirement(config: Config, node: JsonObject) -> list[JsonObject]:
    execution = node["execution"]
    claims = reservations(config, execution)
    names = [c["name"] for c in claims if attempted_publisher(c)]
    saved, _ = Repository(config["owner"]).read(index(execution, publisher=True))
    if saved is None:
        # Legacy executions can still retire a known publisher. Silence proves nothing.
        if not names and publication(node):
            raise ValueError(RESTORE_PUBLISHER)
    else:
        expected = json.dumps(names[0]).encode() if names else prelaunch(execution)
        if saved != expected:
            raise ValueError(RESTORE_PUBLISHER)
    if len(names) > 1:
        raise ValueError(RESTORE_PUBLISHER)
    return claims


def writers_to_retire(config: Config, node: JsonObject) -> list[str]:
    """A review can post a reply even when the tested head needs no push."""
    if not publication(node):
        return []
    return [
        claim["name"]
        for claim in for_retirement(config, node)
        if claim["attempted"] and claim["role"] in ("publisher", "reply")
    ]


def by_execution(workspace: Workspace, execution: str) -> list[str]:
    return [record["name"] for record in reservations(workspace.config, execution)]


def start(workspace: Workspace, name: str) -> JsonObject:
    """Fence a second create even if the first command never returned."""
    repo = Repository(workspace.config["owner"])
    saved, sha = read(repo, workspace.config, name)
    if saved["attempted"] or saved["id"] is not None:
        raise ValueError("Reconcile the previous sandbox creation before retrying")
    if saved["role"] == "publisher":
        # Only the first publisher may replace this execution's pre-launch record.
        key = index(saved["execution"], publisher=True)
        raw, token = repo.read(key)
        if not token or raw != prelaunch(saved["execution"]):
            raise ValueError(RESTORE_PUBLISHER)
        repo.put(key, json.dumps(name).encode(), token)
    saved["attempted"] = True
    repo.put(path(name), json.dumps(saved).encode(), sha)
    return saved


def verify(workspace: Workspace, name: str, metadata: JsonObject) -> JsonObject:
    """Bind the first matching observation. A name alone never proves ownership."""
    repo = Repository(workspace.config["owner"])
    saved, sha = read(repo, workspace.config, name)
    if (
        not saved["attempted"]
        or not is_object(metadata)
        or metadata.get("name") != name
        or metadata.get("workspace") != saved["workspace"]
        or not isinstance(metadata.get("annotations"), dict)
        or metadata["annotations"].get("agentworks") != saved["marker"]
        or not valid_id(metadata.get("id"))
        or saved["id"] not in (None, metadata["id"])
    ):
        raise ValueError("Cannot verify sandbox ownership")
    if saved["id"] is None:
        saved["id"] = metadata["id"]
        repo.put(path(name), json.dumps(saved).encode(), sha)
    return saved
