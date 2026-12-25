"""Private sandbox reservations survive a lost CLI reply or an interrupted job."""

from __future__ import annotations

import json
import re
import secrets
from typing import TYPE_CHECKING

from . import results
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


REPLY_STAGES = ("review-post", "publish-fix")
PUBLISHING = ("draft", *REPLY_STAGES)
RESTORE_REPLY = "Restore the reply reservation and sandbox index before Retry."
RESTORE_PUBLISHER = "Restore the publisher reservation and sandbox index before Retry."


def writer_index(execution: str, role: str) -> str:
    if role == "publisher":
        return index(execution, publisher=True)
    return f"sandboxes/replies/{execution}.json"


def prelaunch(execution: str) -> bytes:
    return json.dumps(dict(execution=execution, status="not-started")).encode()


def prepare_publisher(config: Config, execution: str, stage: str) -> None:
    """Record which writers have not started before saving a running claim."""
    if stage in PUBLISHING:
        repo = Repository(config["owner"])
        repo.put(index(execution, publisher=True), prelaunch(execution))
        if stage in REPLY_STAGES:
            repo.put(writer_index(execution, "reply"), prelaunch(execution))


def claim(
    config: Config, record: JsonObject, execution: str, attempt: str, *, task: str | None = None
) -> None:
    """Bind the writer reservations and history to the same running attempt."""
    stage = task or record["stage"]
    prepare_publisher(config, execution, stage)
    record.update(status="running", execution=execution, attempt=attempt)
    if task is not None:
        record["checks"]["task"] = task
    record["history"].append(
        dict(
            at=results.timestamp(),
            started=execution,
            stage=stage,
            recovery=record.get("recovery", False) if task else record["recovery"],
        )
    )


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


def execution_stage(node: JsonObject) -> str:
    stage = node["stage"]
    if stage == "checks":
        stage = node.get("checks", {}).get("task")
    # A queued node can already name the next stage while retaining the prior execution.
    if node.get("status") == "queued":
        for entry in reversed(node.get("history", [])):
            if entry.get("started") == node["execution"]:
                return entry.get("stage", stage)
    return stage


def for_retirement(config: Config, node: JsonObject) -> list[JsonObject]:
    execution = node["execution"]
    claims = reservations(config, execution)
    repo = Repository(config["owner"])
    stage = execution_stage(node)
    for role, error in (("publisher", RESTORE_PUBLISHER), ("reply", RESTORE_REPLY)):
        names = [c["name"] for c in claims if c["role"] == role and c["attempted"]]
        if role == "reply" and stage not in REPLY_STAGES and not names:
            continue
        saved, _ = repo.read(writer_index(execution, role))
        if saved is None:
            # Legacy executions can still retire a known writer. Silence proves nothing.
            if not names and stage in PUBLISHING:
                raise ValueError(error)
        else:
            expected = json.dumps(names[0]).encode() if names else prelaunch(execution)
            if saved != expected:
                raise ValueError(error)
        if len(names) > 1:
            raise ValueError(error)
    return claims


def writers_to_retire(config: Config, node: JsonObject) -> list[str]:
    """A review can post a reply even when the tested head needs no push."""
    if execution_stage(node) not in PUBLISHING:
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
    if saved["role"] in ("publisher", "reply"):
        # Only the first writer of this role may replace its pre-launch record.
        key = writer_index(saved["execution"], saved["role"])
        raw, token = repo.read(key)
        if not token or raw != prelaunch(saved["execution"]):
            raise ValueError(RESTORE_REPLY if saved["role"] == "reply" else RESTORE_PUBLISHER)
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
