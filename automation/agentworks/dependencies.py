"""Release a primary only on verified upstream evidence."""

from __future__ import annotations

import json
import re
from typing import TYPE_CHECKING

from . import gateway, integration, results
from .contracts import is_object, load_record

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator
    from typing import Literal

    from .contracts import Config, JsonObject
    from .gateway import Workspace
    from .github import Repository
    from .portfolio import IssueRepository


def next_stage(item: JsonObject, gates: JsonObject) -> str:
    """Decide from every approved edge, even after recording a release."""
    stage = "implement"
    for edge in item["depends_on"]:
        condition, upstream = edge.split(":")
        gate = gates.get(upstream, {})
        if not gate.get("merge"):
            return "prerequisite"
        release = gate.get("release", {})
        if condition == "release" and (
            release.get("merge") != gate["merge"]
            or release.get("installed") is not True
            or release.get("contains_change") is not True
        ):
            stage = "release"
    return stage


def merged(draft: JsonObject, actual: JsonObject) -> str | None:
    """Bind a merge to the expected PR, destination and base."""
    base = actual.get("base")
    if (
        actual.get("html_url") != draft["pr"]
        or not is_object(base)
        or not is_object(repo := base.get("repo"))
        or repo.get("full_name") != draft["destination"]
        or base.get("ref") != draft["base"]
    ):
        raise ValueError("Unexpected prerequisite PR")
    if actual.get("state") == "open":
        return None
    if actual.get("state") != "closed" or type(actual.get("merged")) is not bool:
        raise ValueError("Unverified prerequisite state")
    if not actual["merged"]:
        return None
    sha = actual.get("merge_commit_sha")
    if not isinstance(sha, str) or not re.fullmatch("[0-9a-f]{40}", sha):
        raise ValueError("Missing prerequisite merge commit")
    return sha


def verify(workspace: Workspace, node: JsonObject, issues: JsonObject) -> None:
    """A saved release cannot authorize implementation on stale upstream evidence."""
    from . import checks

    gates = node.get("gates", {})
    if not node.get("linked") or next_stage(node["item"], gates) != "implement":
        raise ValueError("Inspect incomplete prerequisite evidence")
    gateway.inspect(workspace, node["sandbox"], "coding")
    command = gateway.inside(workspace, node["sandbox"])
    for edge in node["item"]["depends_on"]:
        condition, upstream = edge.split(":")
        gate = gates[upstream]
        issue = issues[upstream]
        item = issue["item"]
        draft = issue["draft"]
        expected = gate.get("replacement", draft["pr"])
        if (
            gate["condition"] != condition
            or gate.get("closed")
            or gate.get("pr") != expected
            or gate["target"] != draft["destination"]
            or gate["base"] != draft["base"]
            or gate["target"] != item["target"]
            or gate["base"] != item["base"]
        ):
            raise ValueError("Inspect changed prerequisite destination")
        draft = dict(draft, pr=expected)
        source = checks.Source(command, dict(issue, draft=draft))
        actual = source.fetch(source.root + "/pulls/" + source.number)
        if merged(draft, actual) != gate["merge"]:
            raise ValueError("Inspect changed prerequisite merge before Retry")


def eligible(view: IssueRepository, path: str, config: Config, files: dict[str, str]) -> bool:
    data, token = view.read(path)
    node = load_record(data)
    if node["stage"] not in ("implement", "prerequisite") or not node["item"]["depends_on"]:
        return True
    issues = load_record(view.repo.read(path)[0])["issues"]
    if node.get("released"):
        if next_stage(node["item"], node.get("gates", {})) != "implement":
            raise ValueError("Inspect incomplete prerequisite release")
        if node.get("children") and node["status"] != "running":
            verify(gateway.connect(config), node, issues)
        return True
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
    stage = next_stage(node["item"], gates)
    if stage == "prerequisite":
        node.update(status="waiting")
        save()
        return False
    if stage == "release":
        node.update(stage="release", status="queued")
        integration.run_step(gateway.connect(config), node, node, "question", files, save)
        return False
    verify(gateway.connect(config), node, issues)
    node.update(stage="implement", status="queued", released=True)
    save()
    return True


def pending(root: JsonObject) -> Iterator[tuple[str, str, str]]:
    for identity, consumer in root.get("issues", {}).items():
        if not consumer.get("linked"):
            continue
        # A coordinator can stop after the last merge or the release write.
        # Retain one upstream watch until the consumer has claimed its work.
        if (
            consumer["stage"] in ("prerequisite", "implement")
            and consumer["status"] == "queued"
            and next_stage(consumer["item"], consumer["gates"]) != "prerequisite"
        ):
            upstream = next(iter(consumer["gates"]))
            yield identity, upstream, consumer["gates"][upstream]["pr"]
            continue
        if consumer["stage"] != "prerequisite":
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
    merge = merged(draft, actual)
    if actual["state"] == "open":
        return False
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
        if gate.get("merge"):
            if node["status"] == "queued" and node["stage"] in ("prerequisite", "implement"):
                released.append(identity)
            continue
        if gate.get("closed") or node["stage"] != "prerequisite":
            continue
        gate.update(pr=url, at=results.timestamp())
        if merge:
            gate["merge"] = merge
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
