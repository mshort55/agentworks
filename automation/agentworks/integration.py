"""Run independent contributions together. Only Actions advances the shared ref."""

from __future__ import annotations

import json
import re
import subprocess
import uuid
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import TYPE_CHECKING

from . import delivery, gateway, results, review
from .contracts import load_record
from .github import api

if TYPE_CHECKING:
    from collections.abc import Callable

    from .contracts import Config, JsonObject
    from .gateway import Workspace
    from .github import Store


STATUS = """Use $org-issues and Jira MCP only for the named verified issue.
Read status and visibility before any transition. Never close. Skip a redundant
transition. Verify the exact status after writing. If confirmed unavailable retain
the existing status and return warning naming the key. """
GOALS = {
    "revision-question": """Use Jira MCP to check visibility and ask node.question on
the affected primary exactly once. Give evidence, options and a recommendation.
Leave the PR and issue open. Return wait with the verified Jira discussion URL.
If visibility is uncertain keep it private. No other writes.""",
    "close-pr": """Use the verified Jira evidence and recorded developer decision
to close only the assigned unmerged PR. Require the same PR and tested head.
Never delete a branch, revert or merge. Verify saved state. Return pr, key and
closed true. If uncertain wait. No other writes.""",
    "question": """Use $org-issues on the verified waiting issue via Jira MCP.
Read visibility and previous discussions first. For a closed prerequisite link
its PR and ask whether to drop this work or track a replacement. For a release
state the installable package requirement and ask which version if ambiguous.
Verify one attributed question. Return wait with discussion URL and needed evidence.""",
    "decision": """Recheck the developer's answer on the waiting Jira issue once.
If unanswered or ambiguous wait with the same discussion. For a confirmed decision
return key, answer, decision (drop or replace), and for replace the replacement
PR URL after checking scope, target and base. Return verified true. No writes.""",
    "release": """Read Jira once for the developer's version guidance. Use the
approved outcome and release instructions for gates[upstream]. Identify a release
containing that exact merged change. Check its contents and actually install it
in the consumer environment without committing. Wait on missing proof or failure,
naming any required version. For a missing version propose a question and
return the verified waiting Jira issue URL. No service writes. Return key, version, package, merge (SHA), command (install
check), contains_change and installed true only with verified evidence.""",
    "regression": """Use $tdd and $diagnosing-bugs on the integrated Bug. Without
editing code, confirm the cause and correction against the recorded failure and
rerun the scenario and regression on the exact tested head. Return key, tested,
correction, after (redacted), regression (command) or coverage_gap only if no
suitable regression interface exists. Stop on failure or unconfirmed diagnosis.""",
    "links": """Use $org-issues. For each entry in prerequisites recheck both
verified Jira issues and visibility. Set only genuine Blocks / Is Blocked By links.
On the waiting issue give the condition and link the upstream issue. Reuse existing
links and text. Verify both directions and disclosure. Return key, prerequisites
unchanged, links_verified and disclosure_verified true.""",
    "prepare": """Use started status. No service writes. Verify the source and
approved base and configure the push remote using $org-pull-requests. Leave product/
clean at the detached origin base. Never push. Return key, status, start (base SHA),
push_remote (remote name).""",
    "contribute": """Use started status. No service writes. Use $tdd
before editing in directory, your isolated worktree. Read current instructions
and linked guides there. Use $writing-for-agents for instructions. Never touch
the shared branch, other worktrees or remotes. Incorporate start, the latest
integration SHA, locally into your branch. On Git conflict leave both sides
and return outcome conflict with evidence key, start, files (conflicting paths).
For a clean merge with failing tests investigate here with $diagnosing-bugs.
Reproduce red before green at approved interfaces for observable changes.
Ask before a new interface. Use relevant existing checks for mechanical edits.
Use $org-commits for every commit, including local merge commits. Sign off,
sign when configured or required, include Jira and attribution. Test the combined
clean HEAD. Continue while new evidence narrows the cause. If blocked, propose one
attributed decision brief on the verified issue with evidence and alternatives,
wait with its proposed discussion URL. Return key, status, start, tested (exact
SHA) and checks (command to passed).""",
    "transition": STATUS
    + """Move only the integrated child to Review, never
Code Review. Return key and status.""",
}
GOALS["resolve"] = (
    GOALS["contribute"]
    + """
You are a fresh integration agent. Resolve the recorded conflict using both
sides and approved scope only. If ambiguous leave the integration ref unchanged
and ask as above. Test the resolution. Do not hand the conflict back."""
)
ERRORS = (ValueError, TypeError, OSError, KeyError, subprocess.CalledProcessError)


def git(workspace: Workspace, sandbox: str, directory: str, *args: str) -> str:
    cmd = gateway.inside(workspace, sandbox) + ["git", "-C", directory, *args]
    return subprocess.check_output(cmd, text=True).strip()


def status(node: JsonObject, evidence: JsonObject, expected: str) -> None:
    results.required(evidence, "key", "status")
    if "warning" in evidence:
        results.required(evidence, "warning")
    key = node["issue"]["key"]
    if evidence["key"] != key or (
        evidence["status"] != expected and key not in evidence.get("warning", "")
    ):
        raise ValueError("Unverified Jira transition")


def perform(
    workspace: Workspace, record: JsonObject, node: JsonObject, stage: str, files: dict[str, str]
) -> tuple[JsonObject | None, str | None]:
    """One invocation. The caller persists the claim before dispatch."""
    worker = stage in ("contribute", "resolve")
    common = delivery.COMMON.replace("No delegation or merge.", "No delegation or PR merge.")
    goal = common + GOALS[stage]
    if stage == "prepare" and node["item"]["type"] == "Bug":
        goal += """\nApply $diagnosing-bugs and $tdd. Reproduce the defect before child edits.
Verify the root cause and include cause and before (redacted failure evidence)."""
    task = dict(node, stage=stage, goal=goal)
    if worker:
        task.update(
            primary=record["issue"],
            contributions=[
                dict(item=c["item"], tested=c["integrated"])
                for c in record["children"].values()
                if "integrated" in c
            ],
        )
    session = dict(directory=node.get("directory"), thread=node.get("thread"))
    if not session["thread"]:
        session.pop("thread")
    try:
        raw = gateway.execute(
            workspace, task, files, retained=record["sandbox"], session=session if worker else None
        )
        return results.current(task, raw), session.get("thread")
    except gateway.Interrupted:
        return None, None


def begin(node: JsonObject, stage: str) -> None:
    node.update(
        status="running", operation=stage, execution=uuid.uuid4().hex, attempt=review.attempt()
    )
    node["history"].append(
        dict(
            at=results.timestamp(),
            stage=stage,
            started=node["execution"],
            recovery=node.get("recovery", False),
        )
    )


def finish(node: JsonObject, response: tuple[JsonObject | None, str | None]) -> None:
    result, thread = response
    if result is None:
        if node.get("recovery"):
            raise ValueError("Recovery interrupted. Use Retry")
        node.update(status="queued", recovery=True)
        return
    if result["outcome"] in ("wait", "denied"):
        task = dict(node, stage=node["operation"])
        results.accept(task, json.dumps(result))
        node.update(status=task["status"], blocker=task["blocker"])
        if "error" in task:
            node["error"] = task["error"]
        discussion = result["evidence"].get("discussion", "")
        if re.fullmatch(
            r"https://[^/]+/browse/" + node["issue"]["key"] + r"(?:[?#]\S+)?", discussion
        ):
            node["blocker"]["discussion"] = discussion
        return
    evidence = result["evidence"]
    if result["outcome"] == "conflict" and node["operation"] == "contribute":
        results.only(evidence, "key", "start", "files")
        if (
            evidence.get("key") != node["issue"]["key"]
            or evidence.get("start") != node["start"]
            or not results.strings(evidence.get("files"))
            or not evidence["files"]
        ):
            raise ValueError("Unverified conflict")
        node["conflict"] = evidence
        node.pop("thread", None)
    elif result["outcome"] != "complete":
        raise ValueError("Unexpected integration outcome")
    elif node["operation"] in ("contribute", "resolve"):
        results.only(evidence, "key", "start", "tested", "checks", "status", "warning")
        results.tested(node, evidence)
        status(node, evidence, "In Progress")
        if evidence["start"] != node["start"] or evidence["tested"] == node["start"]:
            raise ValueError("Unexpected contribution start or head")
        node.update(candidate=evidence, thread=thread)
    elif node["operation"] == "close-pr":
        results.only(evidence, "pr", "key", "closed")
        results.confirmed(evidence, "closed")
        if evidence["pr"] != node["draft"]["pr"] or evidence["key"] != node["issue"]["key"]:
            raise ValueError("Wrong PR closure")
        node.update(stage="dropped")
    elif node["operation"] == "decision":
        results.only(evidence, "key", "decision", "answer", "replacement", "verified")
        results.required(evidence, "answer", "key", "decision")
        results.confirmed(evidence, "verified")
        gate = node["gates"][node["upstream"]]
        if evidence["key"] != node["issue"]["key"]:
            raise ValueError("Unexpected Jira decision")
        if evidence["decision"] == "drop":
            node.update(stage="dropped")
        elif evidence["decision"] == "replace":
            url = evidence["replacement"]
            prefix = "https://github.com/" + gate["target"] + "/pull/"
            if not re.fullmatch(re.escape(prefix) + "[1-9][0-9]*", url) or url == gate["pr"]:
                raise ValueError("Unexpected replacement PR")
            gate.update(replacement=url, closed=False)
            node.update(stage="prerequisite")
        else:
            raise ValueError("Unsupported replacement decision")
    elif node["operation"] == "release":
        results.only(
            evidence,
            "key",
            "merge",
            "version",
            "package",
            "command",
            "contains_change",
            "installed",
        )
        results.required(evidence, "version", "package", "command")
        results.confirmed(evidence, "contains_change", "installed")
        gate = node["gates"][node["upstream"]]
        if evidence["merge"] != gate["merge"] or evidence["key"] != node["issue"]["key"]:
            raise ValueError("Wrong release or consumer")
        gate["release"] = evidence
    elif node["operation"] in ("question", "revision-question"):
        raise ValueError("Missing developer decision")
    elif node["operation"] == "prepare":
        bug = node["item"]["type"] == "Bug"
        fields = ("cause", "before") if bug else ()
        results.only(evidence, "key", "start", "push_remote", "status", "warning", *fields)
        results.required(evidence, *fields)
        status(node, evidence, "In Progress")
        results.required(evidence, "start", "push_remote")
        if (
            not re.fullmatch("[0-9a-f]{40}", evidence["start"])
            or not re.fullmatch(r"[\w.][\w.-]*", evidence["push_remote"])
            or node["item"].get("push_remote", evidence["push_remote"]) != evidence["push_remote"]
        ):
            raise ValueError("Invalid integration checkout")
        node["prepare"] = evidence
    elif node["operation"] == "regression":
        results.only(evidence, "key", "tested", "correction", "after", "regression", "coverage_gap")
        if any(node["implementation"][k] != evidence[k] for k in ("tested", "key")):
            raise ValueError("Bug evidence differs from integrated head")
        node["implementation"] = results.implemented(node, dict(node["implementation"], **evidence))
    elif node["operation"] == "links":
        results.only(evidence, "key", "prerequisites", "links_verified", "disclosure_verified")
        results.confirmed(evidence, "links_verified", "disclosure_verified")
        if (
            evidence["key"] != node["issue"]["key"]
            or evidence["prerequisites"] != node["prerequisites"]
        ):
            raise ValueError("Unverified Blocks links")
        node["linked"] = evidence
    elif node["operation"] == "transition":
        results.only(evidence, "key", "status", "warning")
        status(node, evidence, "Review")
        node.update(transition=evidence, stage="integrated")
    node["history"].append(dict(at=results.timestamp(), result=result))
    node.update(
        status="complete" if node["stage"] in ("dropped", "integrated") else "queued",
        recovery=False,
    )


def run_step(
    workspace: Workspace,
    record: JsonObject,
    node: JsonObject,
    stage: str,
    files: dict[str, str],
    save: Callable[[], None],
) -> None:
    while node["status"] == "queued":
        begin(node, stage)
        save()
        try:
            finish(node, perform(workspace, record, node, stage, files))
        except ERRORS as exc:
            node.update(status="failed", error=f"{stage}: {exc}. Inspect before Retry.")
        save()
        if not node.get("recovery") or node["status"] != "queued":
            break


def advance_ref(
    child: JsonObject, read: Callable[..., str], ref: str, save: Callable[[], None]
) -> None:
    value = child["candidate"]
    start, tested = value["start"], value["tested"]
    directory = child["directory"]
    if (
        read(directory, "rev-parse", "HEAD") != tested
        or read(directory, "status", "--porcelain")
        or read(directory, "branch", "--show-current") != directory
    ):
        raise ValueError("Incorrect or dirty child checkout")
    read(directory, "merge-base", "--is-ancestor", start, tested)
    tip = read("product", "rev-parse", ref)
    if tip == start:
        save()
        try:
            read("product", "update-ref", ref, tested, start)
        except subprocess.CalledProcessError:
            if read("product", "rev-parse", ref) == start:
                raise
        tip = read("product", "rev-parse", ref)
    if tip == tested:
        child.update(integrated=value, stage="transition")
    else:
        child["history"].append(dict(at=results.timestamp(), stale=tested, tip=tip))
    child.pop("candidate")
    save()


def combine(repo: Store, path: str, config: Config, files: dict[str, str]) -> None:
    raw, sha = repo.read(path)
    record = load_record(raw)
    if record["stage"] != "implement" or record["status"] not in ("queued", "running"):
        return
    workspace = gateway.connect(config)
    sandbox = record["sandbox"]
    children = record["children"]
    if record.get("coordinator"):
        if api(repo.root + "/actions/runs/" + record["coordinator"])["status"] != "completed":
            return
        gateway.confirm_stopped(workspace, sandbox)
        for node in [record, *children.values()]:
            if node.get("directory"):
                gateway.confirm_stopped(workspace, sandbox, node["directory"] + ".lock")
            if node["status"] == "running":
                if node.get("recovery"):
                    node.update(status="failed", error="Recovery interrupted. Use Retry.")
                else:
                    node.update(status="queued", recovery=True)
    record["coordinator"] = review.attempt()

    def save() -> None:
        nonlocal sha
        data = json.dumps(record).encode()
        repo.put(path, data, sha)
        current, sha = repo.read(path)
        if current != data:
            raise RuntimeError("Superseded integration")

    def read(directory: str, *args: str) -> str:
        return git(workspace, sandbox, directory, *args)

    save()
    try:
        gateway.inspect(workspace, sandbox, "coding")
        item = record["item"]
        branch = item["branch"]
        ref = "refs/heads/" + branch
        if not record.get("prepare"):
            if not any(
                child.get("issue")
                and child["status"] == "queued"
                and all(
                    "integrated" in children[edge.split(":")[1]]
                    for edge in child["item"]["depends_on"]
                )
                for child in children.values()
            ):
                return
            run_step(workspace, record, record, "prepare", files, save)
        if record["status"] != "queued":
            return
        base = record["prepare"]["start"]
        if not record.get("initialized"):
            if read("product", "rev-parse", "refs/remotes/origin/" + item["base"]) != base:
                raise ValueError("Unexpected integration base")
            tip = record.get("revision_base", base)
            if not read("product", "branch", "--list", branch):
                read("product", "branch", branch, tip)
            if read("product", "rev-parse", ref) != tip:
                raise ValueError("Unexpected integration branch")
            record.update(initialized=True)
            save()
        while True:
            batch: list[JsonObject] = []
            for node in children.values():
                if "issue" not in node or node["status"] != "queued" or "transition" in node:
                    continue
                if node.get("candidate"):
                    advance_ref(node, read, ref, save)
                if node.get("integrated"):
                    run_step(workspace, record, node, "transition", files, save)
                    continue
                needs = [children[e.split(":")[1]] for e in node["item"]["depends_on"]]
                if needs and "linked" not in node and all("issue" in n for n in needs):
                    node["prerequisites"] = {n["issue"]["key"]: "integrate" for n in needs}
                    run_step(workspace, record, node, "links", files, save)
                if node["status"] != "queued" or not all("integrated" in n for n in needs):
                    continue
                batch.append(node)
            if not batch:
                break
            for node in batch:
                node["start"] = read("product", "rev-parse", ref)
                if not node.get("directory"):
                    directory = "child-" + uuid.uuid4().hex
                    read(
                        "product",
                        "worktree",
                        "add",
                        "-qb",
                        directory,
                        "../" + directory,
                        node["start"],
                    )
                    node["directory"] = directory
                begin(node, "resolve" if node.get("conflict") else "contribute")
            save()
            with ThreadPoolExecutor(max_workers=len(batch)) as pool:
                pending = {
                    pool.submit(perform, workspace, record, node, node["operation"], files): node
                    for node in batch
                }
                for job in as_completed(pending):
                    node = pending[job]
                    try:
                        finish(node, job.result())
                        save()
                        if "candidate" in node:
                            advance_ref(node, read, ref, save)
                    except ERRORS as exc:
                        node.update(
                            status="failed", error=f"Contribution: {exc}. Inspect before Retry."
                        )
                    save()
        if all(child.get("transition") for child in children.values()):
            read("product", "switch", branch)
            head = read("product", "rev-parse", ref)
            for child in children.values():
                read("product", "merge-base", "--is-ancestor", child["integrated"]["tested"], head)
            latest = next(
                (c["integrated"] for c in children.values() if c["integrated"]["tested"] == head),
                None,
            )
            if not latest:
                raise ValueError("Unverified integration head")
            record["implementation"] = dict(
                record["prepare"],
                tested=head,
                branch=branch,
                checks=latest["checks"],
                base=item["base"],
                destination=item["target"],
                push_target=item["push_target"],
            )
            if item["type"] == "Bug":
                run_step(workspace, record, record, "regression", files, save)
                if record["status"] != "queued":
                    return
            results.implemented(record, record["implementation"])
            delivery.confirm_checkout(workspace, sandbox, record["implementation"], record)
            record.update(stage="verify", status="queued")
    except ERRORS as exc:
        record.update(status="failed", error=f"Integration: {exc}. Inspect before Retry.")
    finally:
        record.pop("coordinator")
        save()
