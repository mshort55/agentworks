"""Revalidate a complete replacement before superseding any delivery."""

from __future__ import annotations

import json
import uuid
from pathlib import Path
from typing import TYPE_CHECKING

from . import gateway, notifications, ownership, portfolio, results
from .contracts import load_record
from .github import api
from .intake import identifier

if TYPE_CHECKING:
    from collections.abc import Iterable

    from .contracts import Config, JsonObject
    from .gateway import Workspace
    from .github import Repository
    from .portfolio import IssueRepository


COMPARE = """
Compare previous_files to the complete new approved files. Retain stable IDs
for surviving issues. Use primary for a prior single item without an ID.
In addition to items and examined (new files only), give impact (primary ID
to reason for changed scope, including cross-repository consumers even if
their ticket text did not change). Include changes in supporting files.
For a valid breakdown with contradictory implementation requirements
give questions (primary ID to the exact unresolved decision). Do not guess.
Omit removed tickets. No writes. Do not repurpose existing keys or branches."""

FIELDS = (
    "run",
    "url",
    "release",
    "runtime",
    "matt",
    "delivery_enabled",
    "revision",
    "origin",
    "digest",
    "snapshot",
    "files",
    "plans",
    "targets",
    "destinations",
    "playground",
)


def select(node: JsonObject, fields: Iterable[str]) -> JsonObject:
    return {key: node[key] for key in fields if key in node}


def conflict(repo: Repository, request: JsonObject, commit: str, current: JsonObject) -> None:
    if any(prior["revision"] == commit for prior in current.get("snapshots", [])):
        return
    key = f"conflicts/{request['run']}/{commit}.json"
    if not repo.read(key)[0]:
        detail = dict(
            request=commit,
            based_on=request["revision"],
            accepted=current["revision"],
            next_action="Inspect the current revision. Obtain fresh approval before revising.",
        )
        repo.create_once(key, json.dumps(detail).encode())


def replace(repo: Repository, config: Config, request: JsonObject, commit: str, path: str) -> None:
    while attempt_replacement(repo, config, request, commit, path) is False:
        continue


def attempt_replacement(
    repo: Repository, config: Config, request: JsonObject, commit: str, path: str
) -> bool | None:
    from . import actions

    selection = request["selection"]
    digest = identifier(selection)
    data, token = repo.read(path)
    old = load_record(data)
    if old["revision"] == commit and digest == old.get("digest"):
        if old["stage"] == "validate" and old["status"] == "running":
            if api(repo.root + "/actions/runs/" + old["attempt"])["status"] != "completed":
                return
            gateway.stop_validation(gateway.connect(config), old["execution"])
            if old.get("recovery"):
                old.update(
                    status="failed", error="Revision validation interrupted again. Use Retry."
                )
                repo.put(path, json.dumps(old).encode(), token)
            else:
                old.update(recovery=True)
                old["history"].append(
                    dict(at=results.timestamp(), error="Revision validation stopped")
                )
                actions.validate(repo, path, config, old, selection["files"], token)
        elif old["stage"] == "validated" and old["delivery_enabled"]:
            apply(repo, path, config, selection["files"], commit)
        return
    if old["revision"] != request["revision"]:
        return conflict(repo, request, commit, old)
    if digest == old.get("digest", old["run"]):
        return
    if selection.get("playground") != old.get("playground"):
        raise ValueError("Revisions cannot change the Playground assignment")
    if request["release"] != old["release"]:
        raise ValueError("Use the pinned release")
    (change,) = api(repo.root + "/commits/" + commit)["files"]
    name = Path(change["filename"]).stem
    prior = select(old, (*FIELDS, "plan"))
    issues = old.get("issues", {})
    if "item" in old:
        issues = {
            old["item"].get("id", "primary"): {
                k: v
                for k, v in old.items()
                if k not in ("notification", "snapshots", "previous", "issues")
            }
        }
    root = dict(
        select(old, FIELDS),
        notification=old["notification"],
        previous=old.get("previous", prior) if old["stage"] == "validate" else prior,
        snapshots=old.get("snapshots", []) + [prior],
        history=old["history"],
        stage="validate",
        status="running",
    )
    notice = root["notification"]
    for event, detail in notifications.events(old):
        if old["status"] == "waiting" or "Decision needed" in detail["action"]:
            history = dict(detail, revision=old["revision"], superseded_by=commit)
            if event in notice.get("sent", {}):
                history["sent"] = notice["sent"][event]
            if event in notice.get("failures", {}):
                history["failure"] = notice["failures"].pop(event)
            notice.setdefault("superseded", {})[event] = history
    if issues:
        root["issues"] = issues
    root.update(
        destinations=request["destinations"],
        origin=old.get("origin", old["revision"]),
        digest=digest,
        snapshot=name,
        revision=commit,
        files=list(selection["files"]),
        plans=selection["plans"],
        targets=selection["targets"],
    )
    root["history"].append(dict(at=results.timestamp(), replaces=old["revision"], revision=commit))
    return actions.validate(repo, path, config, root, selection["files"], token, replacing=True)


def impact(previous: JsonObject, plan: list[JsonObject], evidence: JsonObject) -> dict[str, str]:
    def indexed(items: list[JsonObject]) -> JsonObject:
        return {item.get("id", "primary"): item for item in items}

    before, after = indexed(previous.get("plan", [])), indexed(plan)
    reasons: dict[str, str] = dict(evidence.get("impact", {}))
    reasons.update(evidence.get("questions", {}))
    for identity in before.keys() | after.keys():
        old, new = before.get(identity), after.get(identity)
        if old != new:
            owner = (after[identity] if new else before[identity]).get("parent", identity)
            reasons.setdefault(
                owner, "Removed" if not new else "Added" if not old else "Requirements changed"
            )
    while True:
        count = len(reasons)
        for name, item in after.items():
            for edge in item["depends_on"]:
                source = edge.split(":")[1]
                if source in reasons:
                    reasons.setdefault(name, "Depends on changed " + source)
        if len(reasons) == count:
            return reasons


def stop(workspace: Workspace, node: JsonObject) -> None:
    """Revoke running sandboxes before handing a replacement to a new agent."""
    for current in (node, *node.get("children", {}).values()):
        gateway.retire(workspace, current)
    checks = node.get("checks", {})
    sources = sorted(
        name
        for name in {
            node.get("sandbox"),
            node.get("review_sandbox"),
            checks.get("monitor"),
            checks.get("sandbox"),
        }
        if name is not None
    )
    if not sources:
        return
    node.setdefault("history", []).append(
        dict(
            at=results.timestamp(),
            retained=sources,
            reason="Replaced work. Inspect private OpenShell checkouts before explicit discard.",
        )
    )


def busy(node: JsonObject) -> bool:
    return (
        (node["status"] == "running" and node["stage"] != "review")
        or node.get("coordinator")
        or node.get("checks", {}).get("monitor")
        or any(child["status"] == "running" for child in node.get("children", {}).values())
    )


def quiesce(repo: Repository, workspace: Workspace, root: JsonObject) -> None:
    """The root validation claim blocks new issue claims. Stop existing writers before comparing."""
    from .review import writer_path

    for node in root.get("issues", {}).values():
        if busy(node):
            stop(workspace, node)
        if "draft" in node and node["stage"] != "review":
            path = writer_path(node)
            raw, sha = repo.read(path)
            claim = json.loads(raw or "{}")
            if claim.get("active") and claim["run"] == root["run"]:
                repo.put(path, json.dumps(dict(claim, active=False)).encode(), sha)


def apply(
    repo: Repository, path: str, config: Config, files: dict[str, str], revision: str
) -> None:
    while True:
        try:
            prepared = prepare(repo, path, config, revision)
            break
        except RuntimeError as exc:
            if "HTTP 409" not in str(exc):
                raise
            # Recompute with the latest unrelated progress. Stopping a missing sandbox is safe.
    if not prepared:
        return
    workspace, questions, selected, resume = prepared
    notifications.sync(repo, path)
    for name in questions:
        ask(repo, path, name, workspace, files)
    from . import controls

    for name, node in resume.items():
        portfolio.advance(repo, path, config, controls.snapshot(repo, node), target=name)
    portfolio.advance(repo, path, config, files, selected=selected)


def carry_issue(node: JsonObject, prior: JsonObject) -> None:
    node.update(
        select(
            prior,
            (
                "issue",
                "history",
                "reference",
                "saved_key",
                "github",
                "jira",
                "jira_site",
                "jira_project",
                "parent_key",
                "clarifications",
            ),
        )
    )
    if prior.get("stage") == "jira" and "issue" not in prior:
        if key := prior["item"].get("key"):
            node["item"]["key"] = key
        # The old write may have reached Jira even when no result came back.
        node["recovery"] = True


def prepare(
    repo: Repository, path: str, config: Config, revision: str
) -> tuple[Workspace, dict[str, str], list[str], dict[str, JsonObject]] | None:
    raw, token = repo.read(path)
    root = load_record(raw)
    if root["revision"] != revision or root["stage"] != "validated":
        return
    evidence = root["history"][-1]["result"]["evidence"]
    reasons = impact(root["previous"], root["plan"], evidence)
    for item in root["plan"]:
        item.setdefault("id", "primary")
    planned = portfolio.planned(root)
    old = root.get("issues", {})
    workspace = gateway.connect(config)
    selected: list[str] = []
    resume: dict[str, JsonObject] = {}
    for name, node in planned.items():
        if name not in reasons and name in old:
            prior = planned[name] = old[name]
            if busy(prior):
                prior["history"].append(
                    dict(
                        at=results.timestamp(),
                        stage=prior["stage"],
                        error="Stopped during replacement validation",
                    )
                )
                if prior["stage"] == "jira":
                    prior.update(stage="validated", status="stopped", recovery=True)
                elif prior["stage"] in ("review", "review-post", "assess", "checks"):
                    prior.update(status="queued", recovery=True)
                elif prior["stage"] == "draft":
                    from .controls import restore_draft

                    prior.update(status="queued", recovery=True)
                    restore_draft(workspace, prior)
                else:
                    prior.pop("coordinator", None)
                    for key in (
                        "prepare",
                        "initialized",
                        "revision_base",
                        "implementation",
                        "verification",
                    ):
                        prior.pop(key, None)
                    prior.update(
                        stage="restart", status="queued", children=prior.get("children", {})
                    )
                    for child in prior["children"].values():
                        saved = dict(child)
                        child.clear()
                        child.update(
                            select(saved, (*FIELDS, "item")), stage="planned", status="queued"
                        )
                        carry_issue(child, saved)
                        if "issue" in child:
                            child.update(stage="implement", recovery=False)
                resume[name] = prior
            elif prior["status"] == "queued" and prior["stage"] != "checks":
                resume[name] = prior
            continue
        node["reason"] = reasons.get(name, "New requirement")
        if prior := old.get(name):
            if previous_branch := prior.get("draft", prior["item"]).get("branch"):
                node["item"]["branch"] = previous_branch
            stop(workspace, prior)
            carry_issue(node, prior)
            node.update(select(prior, ("draft",)))
            if "draft" in prior:
                previous_checks = prior.get("checks", prior.get("limits", {}))
                node["limits"] = select(previous_checks, ("batches", "retries", "rate_retry"))
                pending = previous_checks.get("pending", {})
                if pending.get("kind") == "batch" and pending["tested"] != pending["start"]:
                    node["pending_batch"] = pending
            if "issue" in node:
                node.update(stage="restart", status="queued", recovery=False)
                for child_id, child in node["children"].items():
                    original = prior.get("children", {}).get(child_id, {})
                    carry_issue(child, original)
                    if "issue" in original:
                        child.update(stage="implement", recovery=False, reason=node["reason"])
                        if (
                            node.get("draft")
                            and original["item"] == child["item"]
                            and "transition" in original
                        ):
                            child.update(
                                select(original, ("integrated", "transition", "stage", "status"))
                            )
        selected.append(name)
    questions = dict(evidence.get("questions", {}))
    for name in old.keys() - planned.keys():
        prior = old[name]
        if prior["stage"] in ("removed", "dropped"):
            planned[name] = prior
            continue
        stop(workspace, prior)
        node = dict(prior, **select(root, FIELDS))
        node.update(stage="removed", reason="Removed from approved plan", recovery=False)
        if "issue" in prior:
            questions[name] = (
                "Requirement removed. Which work should close? Keep both open or close only the PR."
            )
        else:
            node.update(stage="dropped", status="complete")
        planned[name] = node
    for name, question in questions.items():
        node = planned[name]
        node.update(question=question, status="queued")
        if name in selected:
            selected.remove(name)
    root.update(stage="delivery", status="active", issues=planned, impact=reasons)
    repo.put(path, json.dumps(root).encode(), token)
    return workspace, questions, selected, resume


def ask(
    repo: Repository, path: str, identity: str, workspace: Workspace, files: dict[str, str]
) -> None:
    from . import checks, integration

    view = portfolio.IssueRepository(repo, path, identity)
    raw, token = view.read(path)
    node = load_record(raw)
    save = view.saver(node, token)
    node.update(status="queued", execution=uuid.uuid4().hex)
    node.pop("error", None)
    save()
    if "issue" not in node:
        node.update(
            status="waiting",
            blocker=dict(
                reason=node["question"],
                affected=[identity],
                discussion=node["url"],
                needed="Supply the decision with Resume",
            ),
        )
        save()
        return
    sandbox = node["sandbox"] = ownership.reserve(workspace, node["execution"], "coding")
    gateway.create(workspace, sandbox, "coding")
    try:
        if node["stage"] == "removed" and "draft" in node:
            source = checks.Source(gateway.inside(workspace, sandbox), node)
            pr = source.fetch(source.root + "/pulls/" + source.number)
            if pr["html_url"] != node["draft"]["pr"]:
                raise ValueError("Unverified removed PR")
            if pr["merged"] is True:
                key = node["issue"]["key"]
                item = node["item"]
                identity = identity + "-followup"
                scope = (
                    "Remove only the obsolete behavior from "
                    + key
                    + " ("
                    + item["outcome"]
                    + "). Preserve all unrelated behavior. Test both removal and preservation."
                )
                node["proposal"] = dict(
                    select(
                        item, ("base", "target", "push_target", "push_remote", "required_checks")
                    ),
                    id=identity,
                    type="Task",
                    outcome=scope,
                    branch="agentworks/" + node["run"][:12] + "-" + identity,
                    title="Follow up on " + key,
                    pr="Follow up on " + key,
                    depends_on=[],
                )
                node.update(
                    status="waiting",
                    merged=True,
                    blocker=dict(
                        reason=f"{key} merged in {pr['html_url']}. Remove only the obsolete behavior in a separate PR?",
                        affected=[key],
                        discussion=node["url"],
                        needed="Resume with approve follow-up or decline.",
                    ),
                )
                save()
                return
        integration.run_step(workspace, node, node, "revision-question", files, save)
    finally:
        gateway.remove(workspace, sandbox)


def decide(
    repo: Repository,
    path: str,
    config: Config,
    view: IssueRepository,
    node: JsonObject,
    token: str | bytes | None,
    request: JsonObject,
    files: dict[str, str],
) -> None:
    from . import controls, integration

    answer = controls.recheck(config, request, node, files)
    if not answer:
        return
    save = view.saver(node, token)
    decision = answer.strip().lower()
    node["history"].append(dict(at=results.timestamp(), decision=answer, blocker=node["blocker"]))
    if decision in ("decline", "keep both open"):
        node.pop("blocker")
        node.update(stage="dropped", status="complete")
        save()
    elif node.get("merged") and decision == "approve follow-up":
        item = node["proposal"]
        identity = item["id"]
        raw, sha = repo.read(path)
        root = load_record(raw)
        if (
            json.dumps(root["issues"][view.identity]).encode() != token
            or identity in root["issues"]
        ):
            return
        root["plan"].append(item)
        if item["target"] not in root["targets"]:
            root["targets"].append(item["target"])
        results.plan(root, dict(items=root["plan"], examined=root["files"]))
        root["issues"][identity] = portfolio.planned(root)[identity]
        root["issues"][identity]["clarifications"] = [
            dict(at=results.timestamp(), answer=answer, approved=item, prior=node["draft"]["pr"])
        ]
        node.update(stage="dropped", status="complete")
        node.pop("blocker")
        root["issues"][view.identity] = node
        repo.put(path, json.dumps(root).encode(), sha)
        portfolio.advance(repo, path, config, files, target=identity)
    elif (
        not node.get("merged")
        and "draft" in node
        and decision == "close only the pr"
        and node["blocker"]["discussion"] != node["url"]
    ):
        workspace = gateway.connect(config)
        sandbox = node["sandbox"] = ownership.reserve(workspace, node["execution"], "coding")
        node.update(status="queued")
        save()
        gateway.create(workspace, sandbox, "coding")
        try:
            integration.run_step(workspace, node, node, "close-pr", files, save)
        finally:
            gateway.remove(workspace, sandbox)
