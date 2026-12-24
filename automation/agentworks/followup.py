"""Verified post-review tasks. A saved claim precedes every fresh worker."""

from __future__ import annotations

import json
import re
import uuid
from typing import TYPE_CHECKING

from . import delivery, gateway, ownership, results, review
from .notifications import DISCLOSURE

if TYPE_CHECKING:
    from collections.abc import Callable

    from .checks import Source
    from .contracts import JsonObject
    from .gateway import Workspace


HANDOFF = """Use $org-issues. Verify the primary key, identity, the approved private visibility
and Jira link to github_evidence.pr at github_evidence.head. The read-only monitor
has rechecked the current GitHub head, CI, CodeRabbit attempt and all discussions.
Read Jira MCP first, including on recovery. Reuse the one exact existing handoff
by PR and tested SHA, or after confirming absence post only checks.body. Recheck
the Jira link immediately before posting. Verify comment, credit, author and link on
read-back. Move the primary to exactly Review if needed and available, verify,
otherwise retain the status and include warning naming the key only for a
confirmed unavailable transition. Never close. Return key, pr, tested, body,
comment (Jira URL), status, optional warning, verified and no_blockers true."""


def github_evidence(workspace: Workspace, record: JsonObject) -> JsonObject:
    """The monitor alone can recheck GitHub before each Jira handoff attempt."""
    from . import jobs, roles

    if TYPE_CHECKING:
        from observe import Source
    else:
        from .observe import Source

    draft, state = record["draft"], record["checks"]
    head = state["head"]
    command = gateway.inside(workspace, state["monitor"])
    scope = dict(
        draft, operation="handoff", target=draft["destination"], expected=head, tested=head
    )
    roles.reconcile(command, scope, saved=draft["pr"])
    source = Source(command, {"draft": record["draft"], "github": record["github"]})
    current, manual, checks, signal = source.inspect(head)
    feedback = source.feedback(current, state.get("requested", state["since"]))
    if (
        current["draft"]
        or not manual
        or not jobs.manual_merge(draft["destination"], record)
        or state["ci"] != "passed"
        or not checks
        or checks != state["required"]
        or not signal
        or signal != state["signal"]
        or feedback != state["feedback"]
        or any(state.get("handled", {}).get(k) != value for k, value in feedback.items())
    ):
        raise ValueError("GitHub evidence changed before Jira handoff")
    source.read(head)
    return dict(pr=draft["pr"], head=head, required=checks, signal=signal, feedback=feedback)


def invoke(
    workspace: Workspace,
    record: JsonObject,
    files: dict[str, str],
    save: Callable[[], None],
    stage: str,
    goal: str,
) -> JsonObject | None:
    state = record["checks"]
    sandbox = state["sandbox"]
    if record["status"] == "running":
        gateway.confirm_stopped(workspace, sandbox)
        if record.get("recovery"):
            raise ValueError("Recovery interrupted")
        record["recovery"] = True
    while True:
        execution = uuid.uuid4().hex
        ownership.prepare_publisher(workspace.config, execution, stage)
        record.update(status="running", execution=execution, attempt=review.attempt())
        state["task"] = stage
        record["history"].append(
            dict(
                at=results.timestamp(),
                stage=stage,
                started=execution,
                recovery=record.get("recovery", False),
            )
        )
        save()
        task = dict(record, stage=stage)
        try:
            result = review.call(workspace, sandbox, task, delivery.COMMON + goal, files)
        except gateway.Interrupted as error:
            gateway.confirm_stopped(workspace, sandbox)
            if record.get("recovery"):
                raise ValueError("Recovery interrupted") from error
            record["recovery"] = True
            continue
        if result["outcome"] in ("wait", "denied"):
            results.accept(task, json.dumps(result))
            record.update(status=task["status"], blocker=task["blocker"])
            discussion = result["evidence"].get("discussion", "")
            if re.fullmatch(
                r"https://[^/]+/browse/" + record["draft"]["key"] + r"[?#]\S+", discussion
            ):
                record["blocker"]["discussion"] = discussion
            if task.get("error"):
                record["error"] = task["error"]
            return
        if result["outcome"] != "complete":
            raise ValueError("Unexpected follow-up outcome")
        record.update(status="queued", recovery=False)
        return result


def handoff(
    workspace: Workspace, record: JsonObject, files: dict[str, str], save: Callable[[], None]
) -> None:
    state, draft = record["checks"], record["draft"]
    state["body"] = f"{DISCLOSURE}\n\n{draft['pr']} is ready for final review at {state['head']}."
    result = invoke(workspace, record, files, save, "handoff", HANDOFF)
    if result is None:
        return
    evidence = result["evidence"]
    results.only(
        evidence,
        "key",
        "pr",
        "tested",
        "body",
        "comment",
        "status",
        "warning",
        "verified",
        "no_blockers",
    )
    results.required(evidence, "key", "pr", "tested", "body", "comment", "status")
    results.confirmed(evidence, "verified", "no_blockers")
    if "warning" in evidence:
        results.required(evidence, "warning")
    if (
        evidence["key"] != draft["key"]
        or evidence["pr"] != draft["pr"]
        or evidence["tested"] != state["head"]
        or evidence["body"] != state["body"]
        or not re.fullmatch(
            r"https://[^/]+/browse/" + draft["key"] + r"[?#]\S+", evidence["comment"]
        )
        or (
            evidence["status"] != "Review"
            and (
                evidence["status"] != record["implementation"]["status"]
                or draft["key"] not in evidence.get("warning", "")
            )
        )
    ):
        raise ValueError("Unverified Jira handoff")
    record["history"].append(dict(at=results.timestamp(), result=result))
    record.update(stage="handoff", status="complete", handoff=evidence)


FIX = """Work locally in product/ at checks.head, on the approved branch and
push remote. Never push, post replies or edit remote content. Consult $tdd
before editing, $diagnosing-bugs when warranted and $writing-for-agents for
instructions. Reproduce observable defects red at an approved seam then green.
Keep coverage. Use $org-architecture on the full diff and $org-commits
for each commit (sign-off, required signing, Jira and attribution). Retest all
item.required_checks and current branch checks. Return key, start, tested (full
SHAs), checks (command to passed), decisions (array). For a product decision,
propose one question and wait with the verified primary issue URL. Keep technical decisions off Jira.
"""
BATCH = """You are one fresh CodeRabbit subagent for this completed review.
Inspect the submitted review, top-level feedback and all open threads including
outdated ones via gh. Group duplicates across summaries, prior dispositions
and inline comments. Verify each suggestion against the code. Act on checks.work
together. Return one decision per supplied id with id, action (fixed, deferred
for optional work, rejected or unresolved) and public-safe reason with evidence.
Defer only optional changes. At checks.batches >= 3 do not edit. Mark required
fixes unresolved. For no edits return start as tested with current checks."""
CI = """Read the failing checks.failure URL and logs via gh. Compare actual
results with each previous prediction. Record a distinct observation, hypothesis,
prediction and result of a discriminating check as strings in diagnosis.
Make one tested correction only if new evidence supports it. No arbitrary attempt
limit. If no further supported step, return diagnosis and help (specific public
question) only. For a fix give decisions as an empty array."""
PUBLISH = """You are the parent. Inspect the saved checks.pending results against
the open PR, both repositories, head, branch and remote. Never edit code. Never
repeat analysis, delegation, push or replies. Verify GitHub identity and supplied Jira evidence.
Compare actual head to pending.tested. Never push or update Jira.
Reconcile prior replies on every page. Respond to original
findings with tested SHA, batch number for CodeRabbit fixes and check evidence
or reasons for deferral. Include the exact original finding URL for a top-level reply. Keep optional deferred threads open. Never resolve a
thread on the developer's behalf. Re-read and verify the head, bodies, credit and
links. Return head, verified true, replies (map from each decision id to verified
reply URL, empty for CI) and disclosure_verified true."""


def correction(record: JsonObject, result: JsonObject) -> str | None:
    state = record["checks"]
    evidence = result["evidence"]
    if result["stage"] == "ci":
        diagnosis = evidence["diagnosis"]
        fields = ("observation", "hypothesis", "prediction", "result")
        results.only(diagnosis, *fields)
        results.required(diagnosis, *fields)
        prior = state.setdefault("diagnoses", [])
        repeated = any(all(item[f] == diagnosis[f] for f in fields[:3]) for item in prior)
        prior.append(diagnosis)
        if "help" in evidence or repeated:
            if "help" in evidence:
                results.only(evidence, "diagnosis", "help")
                results.required(evidence, "help")
            question = evidence.get("help", "Please suggest a new diagnostic check.")
            return (
                f"{state['failure']['url']} — {diagnosis['hypothesis']}. "
                f"Expected {diagnosis['prediction']}. Observed {diagnosis['result']}. {question}"
            )
    fields = ("diagnosis",) if result["stage"] == "ci" else ()
    results.only(evidence, "key", "start", "tested", "checks", "decisions", *fields)
    results.tested(record, evidence)
    if (
        evidence["start"] != state["head"]
        or not isinstance(evidence["decisions"], list)
        or not set(record["item"]["required_checks"]) <= evidence["checks"].keys()
    ):
        raise ValueError("Incomplete correction evidence")
    missing = set(state["work"])
    fixed = result["stage"] == "ci"
    for item in evidence["decisions"]:
        results.only(item, "id", "action", "reason")
        results.required(item, "id", "action", "reason")
        if item["id"] not in missing or item["action"] not in (
            "fixed",
            "deferred",
            "rejected",
            "unresolved",
        ):
            raise ValueError("Unverified disposition")
        missing.remove(item["id"])
        if item["action"] == "unresolved":
            return "Please address the required finding at " + state["work"][item["id"]]["url"]
        fixed |= item["action"] == "fixed"
    if missing or fixed != (evidence["tested"] != state["head"]):
        raise ValueError("Inconsistent correction")
    if fixed and result["stage"] == "batch" and state["batches"] >= 3:
        return (
            "Three CodeRabbit fix batches used. Please inspect "
            + next(iter(state["work"].values()))["url"]
        )
    state["pending"] = dict(evidence, kind=result["stage"])


def publish(
    workspace: Workspace,
    source: Source,
    record: JsonObject,
    files: dict[str, str],
    save: Callable[[], None],
) -> bool | None:
    state = record["checks"]
    pending = state["pending"]
    result = invoke(workspace, record, files, save, "publish-fix", PUBLISH)
    if result is None:
        return
    value = result["evidence"]
    results.only(value, "head", "verified", "disclosure_verified", "replies")
    results.confirmed(value, "verified", "disclosure_verified")
    if (
        value["head"] != pending["tested"]
        or not isinstance(value["replies"], dict)
        or value["replies"].keys() != state["work"].keys()
        or any(
            not re.fullmatch(
                re.escape(record["draft"]["pr"]) + r"#(?:issuecomment-|discussion_r)\d+", url
            )
            for url in value["replies"].values()
        )
    ):
        raise ValueError("Unverified fix or replies")
    source.read(value["head"])
    record["history"].append(dict(at=results.timestamp(), result=result))
    state.pop("pending")
    state.setdefault("handled", {}).update(state["work"])
    if value["head"] != state["head"]:
        if pending["kind"] == "batch":
            state["batches"] += 1
        for key in ("delay", "requested", "attempt_at", "before", "rate_deadline", "feedback"):
            state.pop(key, None)
        state.update(head=value["head"], since=state["push_time"], ci="pending", signal=None)
    else:
        return True
