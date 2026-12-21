"""Release a primary only on verified upstream evidence."""

from __future__ import annotations

import json
import re
from typing import TYPE_CHECKING

from . import gateway, integration, results
from .contracts import load_record

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator
    from typing import Literal

    from .contracts import Config, JsonObject
    from .github import Repository
    from .portfolio import IssueRepository


def eligible(view: IssueRepository, path: str, config: Config, files: dict[str, str]) -> bool:
    data, token = view.read(path)
    node = load_record(data)
    if node["stage"] not in ("implement", "prerequisite") or not node["item"]["depends_on"]:
        return True
    if node.get("released"):
        return True
    issues = load_record(view.repo.read(path)[0])["issues"]
    gates = node.setdefault("gates", {})
    for edge in node["item"]["depends_on"]:
        condition, identity = edge.split(":")
        source = issues[identity]
        gates.setdefault(
            identity,
            dict(condition=condition, target=source["item"]["target"], base=source["item"]["base"]),
        )
    if node["stage"] == "prerequisite" and node["status"] != "queued":
        return False
    node.update(stage="prerequisite", status="queued")
    save = view.saver(node, token)

    if not node.get("linked"):
        if not all("issue" in issues[upstream] for upstream in gates):
            save()
            return False
        node["prerequisites"] = {
            issues[k]["issue"]["key"]: value["condition"] for k, value in gates.items()
        }
        integration.run_step(gateway.connect(config), node, node, "links", files, save)
        if "linked" not in node:
            return False
    if not all("merge" in gate for gate in gates.values()):
        node.update(status="waiting")
        save()
        return False
    if any(g["condition"] == "release" and not g.get("release") for g in gates.values()):
        node.update(stage="release", status="queued")
        integration.run_step(gateway.connect(config), node, node, "question", files, save)
        return False
    node.update(stage="implement", status="queued", released=True)
    save()
    return True


def pending(root: JsonObject) -> Iterator[tuple[str, str, str]]:
    for identity, consumer in root.get("issues", {}).items():
        if consumer["stage"] != "prerequisite" or not consumer.get("linked"):
            continue
        for upstream, gate in consumer["gates"].items():
            source = root["issues"][upstream]
            if gate.get("merge") or gate.get("closed") or "draft" not in source:
                continue
            pr = gate.get("replacement", source["draft"]["pr"])
            yield identity, upstream, pr


def observe(
    repo: Repository,
    path: str,
    config: Config,
    record: JsonObject,
    files: dict[str, str],
    view_for: Callable[[str], IssueRepository],
) -> list[str] | Literal[False]:
    """Look only at a currently watched PR. No worker or registry call while open."""
    url = record["draft"]["pr"]
    root = load_record(repo.read(path)[0])
    waiting = [(identity, upstream) for identity, upstream, pr in pending(root) if pr == url]
    if not waiting:
        return False
    workspace = gateway.connect(config)
    consumer = root["issues"][waiting[0][0]]
    from . import checks

    gateway.inspect(workspace, consumer["sandbox"], "coding")
    source = checks.Source(gateway.inside(workspace, consumer["sandbox"]), record)
    actual = source.fetch(source.root + "/pulls/" + source.number)
    draft = record["draft"]
    if (
        actual["html_url"] != url
        or actual["base"]["repo"]["full_name"] != draft["destination"]
        or actual["base"]["ref"] != draft["base"]
    ):
        raise ValueError("Unexpected dependency PR")
    if actual["state"] == "open":
        return False
    if actual["state"] != "closed" or type(actual["merged"]) is not bool:
        raise ValueError("Unverified dependency state")
    if actual["merged"] and not re.fullmatch("[0-9a-f]{40}", actual.get("merge_commit_sha") or ""):
        raise ValueError("Missing merge commit")
    # An early manual closure also ends automated work on this PR.
    if not record.get("replacement_watch"):
        view = view_for(record["portfolio_id"])
        data, sha = view.read(path)
        current = load_record(data)
        if current["stage"] == "checks" and current["status"] == "queued":
            current.update(stage="closed", status="stopped")
            view.put(path, json.dumps(current).encode(), sha)
    released: list[str] = []
    for identity, upstream in waiting:
        view = view_for(identity)
        data, sha = view.read(path)
        node = load_record(data)
        if node["revision"] != record["revision"]:
            from . import controls

            files = controls.snapshot(repo, node)
        gate = node["gates"][upstream]
        if gate.get("closed") or gate.get("merge") or node["stage"] != "prerequisite":
            continue
        gate.update(pr=url, at=results.timestamp())
        if actual["merged"]:
            gate["merge"] = actual["merge_commit_sha"]
            node.update(status="queued")
            view.put(path, json.dumps(node).encode(), sha)
            if eligible(view, path, config, files):
                released.append(identity)
        else:
            gate.update(closed=True)
            node.update(stage="closed-dependency", status="queued", upstream=upstream)
            save = view.saver(node, sha)
            integration.run_step(workspace, node, node, "question", files, save)
    return released
