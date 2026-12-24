"""Bind developer requests to one run, applicable snapshot and waiting operation."""

from __future__ import annotations

import json
import re
import subprocess
import tempfile
import uuid
from pathlib import Path
from typing import TYPE_CHECKING

from . import gateway, notifications, ownership, recovery, release, results, review
from .contracts import load_record
from .intake import identifier

if TYPE_CHECKING:
    from .contracts import Config, JsonObject
    from .gateway import Workspace
    from .github import Repository


def snapshot(repo: Repository, record: JsonObject) -> dict[str, str]:
    name = record.get("snapshot", record["run"])
    request = load_record(repo.read(f"requests/{name}.json?ref={record['revision']}")[0])
    digest = identifier(request["selection"])
    expected = request.get("run") or digest
    if (
        digest != record.get("digest", record["run"])
        or request["release"] != record["release"]
        or expected != record["run"]
        or request.get("destinations") != record.get("destinations")
    ):
        raise ValueError("Unverified approved snapshot")
    return request["selection"]["files"]


def locate(root: JsonObject, target: str | None) -> tuple[JsonObject, str | None, str | None]:
    if "issues" not in root or (root["stage"] == "validate" and target is None):
        if target and target not in (
            root.get("item", {}).get("id"),
            root.get("issue", {}).get("key"),
        ):
            raise ValueError("Unknown target")
        return root, None, None
    for identity, primary in root["issues"].items():
        if target and target in (identity, primary.get("issue", {}).get("key")):
            return primary, identity, None
        for child, item in primary.get("children", {}).items():
            if target and target in (child, item.get("issue", {}).get("key")):
                return item, identity, child
    raise ValueError("Name one issue with --issue ID")


def dispatch(repo: Repository, config: Config, request: JsonObject, commit: str) -> None:
    run = request["run"]
    if not re.fullmatch("[0-9a-f]{64}", run):
        raise ValueError("Invalid run")
    path = f"runs/{run}.json"
    root = load_record(repo.read(path)[0])
    replay = request["operation"] == "revise" and root["revision"] == commit
    if request["revision"] != root["revision"] and not replay:
        if request["operation"] == "revise":
            from . import revisions

            revisions.conflict(repo, request, commit, root)
        return
    if root.get("delivery_enabled") is not True:
        raise ValueError("Inspect the saved run. Delivery approval is unverified.")
    current = release.pin(release.bundle(config, installed=True))
    if request.get("notification"):
        return notifications.sync(repo, path, request["notification"])
    from . import jobs, readiness

    if not jobs.restoring(current) and (
        request["operation"] != "interrupted-validation" or not root.get("recovery")
    ):
        readiness.verify(repo, config, current)
    if root["release"] != current:
        with tempfile.TemporaryDirectory() as directory:
            binding = release.restore(repo, root, Path(directory))
            command = """import json, sys
sys.path.append(".")
from pathlib import Path
from agentworks import controls, github, jobs
config = json.loads(Path("factory.json").read_bytes())
repo = github.Repository(config["owner"])
repo.verify()
request, binding = json.load(sys.stdin)
with jobs.authorized(config, binding):
    controls.dispatch(repo, config, request, sys.argv[1])
"""
            subprocess.run(
                ["python3", "-I", "-S", "-B", "-c", command, commit],
                input=json.dumps([request, binding]),
                text=True,
                cwd=directory,
                check=True,
                env=jobs.restored_environment(),
            )
        return
    if request["operation"] == "interrupted-validation":
        from . import actions

        data, token = repo.read(path)
        node = recovery.interrupted(load_record(data), request)
        if node is None:
            return
        if node["status"] == "failed":
            repo.put(path, json.dumps(node).encode(), token)
        else:
            gateway.stop_validation(gateway.connect(config), node["execution"])
            actions.validate(repo, path, config, node, snapshot(repo, node), token)
    elif request["operation"] == "revise":
        from . import revisions

        revisions.replace(repo, config, request, commit, path)
    elif request["operation"] == "review-pr":
        manual(repo, config, request, root, path)
    else:
        recover(repo, config, request, root, path)
    notifications.sync(repo, path)


def recover(
    repo: Repository, config: Config, request: JsonObject, root: JsonObject, path: str
) -> bool | None:
    from . import actions, portfolio

    target = request.get("target")
    _, primary, child = locate(root, target)
    current = portfolio.IssueRepository(repo, path, primary) if primary else repo
    if child:
        current = portfolio.IssueRepository(current, path, child)
    data, token = current.read(path)
    node = load_record(data)
    retry = request["operation"] == "retry"
    if retry and node["stage"] == "validate":
        if not recovery.retryable(node, request):
            return
    elif node["status"] != ("failed" if retry else "waiting") or node.get(
        "execution"
    ) != request.get("execution"):
        return
    files = snapshot(repo, node)
    if node.get("cancellation", {}).get("cleanup") == "uncertain":
        workspace = gateway.connect(config)
        if node["stage"] == "validate":
            gateway.stop_validation(workspace, node["execution"])
        else:
            gateway.retire(workspace, node)
        node["cancellation"]["cleanup"] = "stopped"
    elif retry and node["stage"] == "validate" and node.get("recovery"):
        # The failure recorder has no worker access. Retire the prior
        # validation under fresh authority before spending Retry.
        gateway.stop_validation(gateway.connect(config), node["execution"])
    elif retry and (
        node["stage"] in ("draft", "review-post")
        or (node["stage"] == "checks" and node["checks"].get("task") == "publish-fix")
    ):
        # A failed transfer can leave a publisher alive. Keep the failed
        # execution until we confirm its publisher is gone.
        for claim in ownership.for_retirement(config, node["execution"]):
            if claim["role"] == "publisher" and claim["attempted"]:
                gateway.remove(gateway.connect(config), claim["name"])
    if node["stage"] == "removed" or node.get("question"):
        from . import revisions

        if primary is None or not isinstance(current, portfolio.IssueRepository):
            raise ValueError("Expected a primary issue")
        if retry:
            return revisions.ask(repo, path, primary, gateway.connect(config), files)
        if node["stage"] == "removed":
            return revisions.decide(repo, path, config, current, node, token, request, files)
    if not retry:
        if primary and node["stage"] in ("release", "closed-dependency"):
            return portfolio.resume(repo, path, config, files, primary)
        if "blocker" not in node:
            return
        answer = recheck(config, request, node, files)
        if not answer:
            return
        if candidate := node["blocker"].get("candidate"):
            choice = answer.strip().lower()
            if choice == "reuse " + candidate.lower():
                node["item"]["key"] = candidate
                node.pop("reference")
            elif choice != "create separately":
                return
        node.pop("question", None)
        node.setdefault("clarifications", []).append(
            dict(
                revision=node["revision"],
                at=results.timestamp(),
                answer=answer,
                discussion=node["blocker"]["discussion"],
            )
        )
    node["history"].append(
        dict(
            at=results.timestamp(),
            operation=request["operation"],
            error=node.pop("error", ""),
            blocker=node.pop("blocker", None),
        )
    )
    node.update(status="queued", recovery=retry or node.get("recovery", False))
    if retry and node["stage"] == "checks" and "pending" not in node["checks"]:
        node["checks"]["recheck"] = None
    if node["stage"] == "validate":
        node.update(status="running", recovery=False)
        if isinstance(token, bytes):
            raise ValueError("Expected a run revision")
        return actions.validate(repo, path, config, node, files, token)
    if node["stage"] in ("release", "closed-dependency"):
        from . import integration

        if not isinstance(current, portfolio.IssueRepository):
            raise ValueError("Expected a dependency issue")
        save = current.saver(node, token)
        integration.run_step(gateway.connect(config), node, node, node["operation"], files, save)
        if node["status"] != "queued":
            return
        if node["stage"] == "release":
            node["stage"] = "prerequisite"
            save()
        return portfolio.advance(repo, path, config, files, target=primary)
    if node["stage"] == "draft":
        restore_draft(gateway.connect(config), node)
    current.put(path, json.dumps(node).encode(), token)
    if node["status"] != "queued":
        return
    if primary:
        portfolio.advance(repo, path, config, files, target=primary)
    else:
        actions.advance(repo, path, config, files)


def restore_draft(workspace: Workspace, node: JsonObject) -> None:
    """A lost checkout can only be recovered from the exact tested remote ref."""
    from . import delivery

    if review.stopped(workspace, node["sandbox"]):
        return
    sandbox = ownership.reserve(workspace, node["execution"], "coding")
    gateway.create(workspace, sandbox, "coding")
    try:
        command = gateway.inside(workspace, sandbox)
        item = node["implementation"]
        subprocess.run(
            command
            + [
                "gh",
                "repo",
                "clone",
                item["push_target"],
                "product",
                "--",
                "--single-branch",
                "--branch",
                item["branch"],
            ],
            check=True,
        )
        if item["push_remote"] != "origin":
            subprocess.run(
                command
                + ["git", "-C", "product", "remote", "rename", "origin", item["push_remote"]],
                check=True,
            )
        delivery.confirm_checkout(
            workspace, sandbox, node["verification"], dict(node, restored_from_remote=True)
        )
        node.update(sandbox=sandbox, restored_from_remote=True)
    except (ValueError, subprocess.CalledProcessError):
        node.update(
            status="failed",
            error="Missing checkout. Unpublished work unavailable. "
            "Could not confirm the tested remote commit. Inspect before Retry.",
        )
        gateway.remove(workspace, sandbox)


def recheck(
    config: Config, request: JsonObject, node: JsonObject, files: dict[str, str]
) -> str | None:
    discussion = node["blocker"]["discussion"]
    if discussion == node["url"]:
        results.required(request, "answer")
        return request["answer"]
    task = dict(
        node,
        stage="answer",
        execution=uuid.uuid4().hex,
        status="running",
        goal="No writes. Recheck the single linked discussion and relevant evidence "
        "once via Jira MCP or gh. Verify the developer's identity, current head, "
        "visibility and sufficiency within approved scope. Return JSON copying run, "
        "revision, execution and stage. Return outcome wait and empty evidence if "
        "unresolved. Otherwise complete with evidence answer, discussion and verified true. "
        "For an existing PR include head, its verified current commit SHA.",
    )
    result = results.current(task, gateway.execute(gateway.connect(config), task, files))
    if result["outcome"] == "complete":
        evidence = result["evidence"]
        results.required(evidence, "answer")
        results.confirmed(evidence, "verified")
        if evidence.get("discussion") == discussion:
            if "draft" in node and node["stage"] in ("assess", "checks"):
                if not re.fullmatch("[0-9a-f]{40}", evidence.get("head", "")):
                    return
                if node["stage"] == "assess":
                    node["review"]["remote"] = evidence["head"]
                elif "pending" not in node["checks"]:
                    node["checks"]["recheck"] = evidence["head"]
            return evidence["answer"]


def published(node: JsonObject, pr: str, owner: str) -> bool:
    return (
        node.get("github") == owner
        and node.get("draft", {}).get("pr") == pr
        and any(
            row.get("result", {}).get("stage") == "draft"
            and row["result"].get("outcome") == "complete"
            and row["result"]["evidence"]["pr"] == pr
            for row in node["history"]
        )
    )


def review_request(repo: Repository, pr: str, full: bool) -> JsonObject | None:
    from . import watchers

    for _, root in watchers.runs(repo):
        for name, node in root.get("issues", {None: root}).items():
            if not published(node, pr, repo.owner):
                continue
            draft = node["draft"]
            key = draft["destination"].lower() + "/" + pr.split("/")[-1]
            active = load_record(repo.read("writers/" + key + ".json")[0] or "{}")
            if active.get("active") or node["stage"] != "handoff":
                print(active.get("stage", node["stage"]), active.get("url", node["url"]))
                return
            return dict(
                operation="review-pr",
                pr=pr,
                full=full,
                target=name,
                run=node["run"],
                revision=root["revision"],
                execution=node["execution"],
            )
    raise ValueError("No factory publication found. Use local code-review.")


def manual(
    repo: Repository, config: Config, request: JsonObject, root: JsonObject, path: str
) -> None:
    import time

    from . import checks, portfolio, watchers

    _, primary, child = locate(root, request["target"])
    current = portfolio.IssueRepository(repo, path, primary) if primary else repo
    raw, token = current.read(path)
    node = load_record(raw)
    if child or not published(node, request["pr"], repo.owner):
        raise ValueError("Use local code-review")
    if node["stage"] != "handoff" or node["execution"] != request["execution"]:
        print(node["stage"], node["url"])
        return
    files = snapshot(repo, node)
    workspace = gateway.connect(config)
    with review.writer(repo, node, workspace) as active:
        if active or current.read(path)[0] != raw:
            print((active or node)["url"])
            return
        sandbox = ownership.reserve(workspace, node["execution"], "coding")
        gateway.create(workspace, sandbox, "coding")
        try:
            source = checks.Source(gateway.inside(workspace, sandbox), node)
            head = source.fetch(source.root + "/pulls/" + source.number)["head"]["sha"]
            source.read(head)
        finally:
            gateway.remove(workspace, sandbox)
        previous = node.pop("checks")
        node["history"].append(
            dict(at=results.timestamp(), checks=previous, review=node.pop("review"))
        )
        node["manual"] = dict(handoff=node.pop("handoff"), full=request["full"])
        node.update(
            stage="review", status="queued", recovery=False, draft=dict(node["draft"], head=head)
        )
        current.put(path, json.dumps(node).encode(), token)
        notifications.sync(repo, path)
        review.advance(current, path, config, files, claimed=True)
        data, token = current.read(path)
        node = load_record(data)
        if node["stage"] != "checks":
            return
        node["checks"] = dict(
            head=node["review"]["tested"],
            since=time.time(),
            batches=previous["batches"],
            retries=previous["retries"],
        )
        current.put(path, json.dumps(node).encode(), token)
    try:
        checks.advance(current, path, config, files)
    finally:
        watchers.schedule(repo)
