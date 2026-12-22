"""Authorize one scoped operation against the current private run and installed job."""

from __future__ import annotations

import json
import re
import subprocess
from pathlib import Path
from typing import TYPE_CHECKING, Literal, overload

from . import hosted, jobs
from .contracts import is_object, load_record
from .intake import PLAYGROUND, PLAYGROUND_PROJECT, jira_project

if TYPE_CHECKING:
    from .contracts import Config, JsonObject


FOLLOW_UP = {
    "start": ("prepare", "contribute", "resolve", "implement"),
    "findings": ("verify", "review-post", "publish-fix"),
    "link-pr": ("draft",),
    "question": (
        "question",
        "assess",
        "contribute",
        "resolve",
        "implement",
        "verify",
        "prepare",
        "regression",
        "ci",
        "batch",
        "release",
    ),
}


def authorize(task: JsonObject, permission: JsonObject, *, recheck: bool = True) -> None:
    from . import review, targets
    from .github import Repository

    config = jobs.current()
    if recheck:
        try:
            jobs.revalidate(writing=True)
        except hosted.Blocked:
            raise ValueError(
                "The Actions attempt or its authority changed. Inspect before Retry."
            ) from None
        targets.recheck(config, task, permission["target"])
    raw = Repository(config["owner"]).read(f"runs/{task['run']}.json")[0]
    root = load_record(raw)
    if "issues" in root and root["stage"] != "delivery":
        raise ValueError("Superseded delivery. Reconcile the saved work.")
    nodes = [
        node
        for primary in root.get("issues", {"primary": root}).values()
        for node in (primary, *primary.get("children", {}).values())
        if node.get("execution") == task["execution"]
    ]
    if len(nodes) != 1:
        raise ValueError("No current delivery claim")
    (saved,) = nodes
    stage = saved["stage"]
    monitor = stage == "checks" and saved["checks"].get("monitor")
    attempt = saved["checks"].get("monitor_attempt") if monitor else saved.get("attempt")
    if (
        attempt != review.attempt()
        or not saved["delivery_enabled"]
        or saved["status"] not in (("running", "queued") if monitor else ("running",))
        or saved.get("cancellation", {}).get("cleanup") == "uncertain"
        or any(
            saved.get(k) != task.get(k)
            for k in (
                "run",
                "revision",
                "item",
                "release",
                "destinations",
                "reference",
                "saved_key",
                "issue",
                "parent_key",
            )
        )
        or saved["item"]["target"] != permission["target"]
    ):
        raise ValueError("The approved task or delivery claim changed")
    if permission["kind"] in ("promotion", "rerun", "notice"):
        if (
            not monitor
            or permission["tested"] != saved["checks"]["head"]
            or permission["pr"] != saved["draft"]["pr"]
        ):
            raise ValueError("Monitor assignment changed")
        return
    current = saved["checks"]["task"] if monitor else saved.get("operation", stage)
    permitted = FOLLOW_UP.get(task["stage"], (task["stage"],))
    if current not in permitted and stage not in permitted:
        raise ValueError("Stage no longer authorized")
    if permission["kind"] in ("publisher", "reply"):
        source = {
            "draft": saved.get("sandbox"),
            "review-post": saved.get("review_sandbox"),
            "publish-fix": saved.get("checks", {}).get("sandbox"),
        }[task["stage"]]
        expected = publication(dict(saved, stage=task["stage"]), source)
        if permission["kind"] == "reply":
            expected = reply(saved, expected)
        if permission != expected:
            raise ValueError("The approved publication changed")
    if permission["kind"] == "close" and not any(
        event.get("decision", "").strip().lower() == "close only the pr"
        for event in saved["history"]
    ):
        raise ValueError("Closing a PR requires the developer decision")


JIRA = {
    "jira": ["create_issue", "update_issue"],
    "start": ["transition_issue"],
    "transition": ["transition_issue"],
    "findings": [],
    "link-pr": ["update_issue"],
    "links": ["link_issue", "add_comment"],
    "question": ["add_comment"],
    "revision-question": ["add_comment"],
    "handoff": ["add_comment", "transition_issue"],
}


@overload
def lookup(task: JsonObject, config: Config, *, check_issue: Literal[False] = False) -> str: ...
@overload
def lookup(task: JsonObject, config: Config, *, check_issue: Literal[True]) -> JsonObject: ...
def lookup(task: JsonObject, config: Config, *, check_issue: bool = False) -> JsonObject | str:
    from . import gateway, ownership

    workspace = gateway.connect(config)
    sandbox = ownership.reserve(workspace, task["execution"], "read-only")
    gateway.create(workspace, sandbox, "read-only")
    try:
        if check_issue:
            context = assignment(task)
            if not context["key"]:
                raise ValueError("Missing verified Jira key")
            expected = dict(
                type=task["item"]["type"],
                visibility=task["destinations"][task["item"]["target"]]["visibility"],
                pr=task.get("draft", {}).get("pr"),
            )
            permission = dict(context, operation="inspect", expected=expected)
            verify_jira(gateway.inside(workspace, sandbox), config, permission)
            return dict(key=context["key"], site=context["site"], **expected)
        command = gateway.inside(workspace, sandbox) + [
            "python3",
            "-I",
            "-c",
            Path(__file__).with_name("jira_gate.py").read_text(),
        ]
        request = dict(site=config["jira_site"], email=config["jira_email"])
        process = subprocess.run(
            command, input=json.dumps(request), capture_output=True, text=True, timeout=60
        )
        if process.returncode:
            raise ValueError("Verify a unique active assignee via Jira MCP before writing")
        return json.loads(process.stdout)
    finally:
        gateway.remove(workspace, sandbox)


def assignment(task: JsonObject) -> JsonObject:
    config, item = jobs.current(), task["item"]
    key = task.get("issue", {}).get("key") or task.get("saved_key") or item.get("key")
    scope = dict(
        installation=config["installation"],
        submitter=config["owner_id"],
        run=task["run"],
        revision=task["revision"],
        target=item["target"],
        key=key,
        reference=task.get("reference"),
        parent=task.get("parent_key", item.get("epic")),
    )
    if not key and not scope["reference"]:
        raise ValueError("Missing issue identity")
    playground = task.get("playground")
    if bool(playground) != (item["target"].lower() == PLAYGROUND.lower()):
        raise ValueError("Playground assignment does not match the configured repository")
    if playground:
        if (
            item["target"] != PLAYGROUND
            or PLAYGROUND.split("/")[0] != config["owner"]
            or item.get("base") != playground["base"]
            or item.get("branch") != f"change/{playground['run']}/{playground['scenario']}"
        ):
            raise ValueError("Verify Playground ownership and the reserved branch")
        if not scope["reference"] or not re.fullmatch(
            "agentworks-[0-9a-f]{32}", scope["reference"]
        ):
            raise ValueError("Require the saved Playground creation reference")
        scope.update(
            playground=playground, prefix="[agentworks Playground] ", label="agentworks-playground"
        )
    value = task["destinations"][item["target"]]
    if value["site"] != config["jira_site"]:
        raise ValueError("Restore the approved Jira site")
    value = dict(value, recipient=task.get("jira") or lookup(task, config))
    if playground and (value["project"] != PLAYGROUND_PROJECT):
        raise ValueError(
            "Confirm the Playground key, reference, run, scenario, title and label through Jira MCP"
        )
    if (
        not re.fullmatch("https://[a-zA-Z0-9.-]+", value["site"])
        or not jira_project(value["project"])
        or (key and not key.startswith(value["project"] + "-"))
        or not isinstance(value.get("recipient"), str)
        or not value["recipient"].strip()
        or task.get("jira", value["recipient"]) != value["recipient"]
        or task.get("jira_site", value["site"]) != value["site"]
        or task.get("jira_project", value["project"]) != value["project"]
    ):
        raise ValueError(
            "Confirm the intended Jira site, project and assignee privately before writing"
        )
    return dict(
        scope,
        site=value["site"],
        project=value["project"],
        recipient=value["recipient"],
        security_level=value["security_level"],
    )


def verify_jira(
    run: list[str], config: Config, permission: JsonObject, evidence: JsonObject | None = None
) -> str | None:
    data = dict(email=config["jira_email"], site=config["jira_site"], permission=permission)
    if evidence is not None:
        data["evidence"] = evidence
    command = run + ["python3", "-I", "-c", Path(__file__).with_name("jira_gate.py").read_text()]
    process = subprocess.run(
        command, input=json.dumps(data), capture_output=True, text=True, timeout=60
    )
    result = json.loads(process.stdout) if not process.returncode else None
    if (
        evidence is not None
        and permission["operation"] == "findings"
        and not permission["reference"]
        and isinstance(result, str)
        and re.fullmatch("[1-9][0-9]*", result)
    ):
        return result
    if result is not True:
        raise ValueError(
            "Check Jira MCP assignment, visibility and saved issue fields before Retry"
        )


def jira(task: JsonObject) -> JsonObject:
    operation = task["stage"]
    context = assignment(task)
    tools = JIRA[operation].copy()
    if operation == "jira" and (task.get("recovery") or context["key"]):
        tools.remove("create_issue")
    if operation != "jira" and not context["key"]:
        raise ValueError("Verify the affected issue first")
    from .notifications import DISCLOSURE

    disclosure = DISCLOSURE + "\n\n"
    question = task.get("question")
    if is_object(question):
        question = question["reason"]
    if operation == "question" and not question:
        question = "Please confirm the required dependency for " + context["key"]
    content = {
        "question": question,
        "revision-question": question,
        "link-pr": task.get("draft", {}).get("pr"),
        "findings": task.get("findings"),
    }.get(operation)
    comment = disclosure + content if content else task.get("checks", {}).get("body")
    previous: JsonObject = task.get("verification", {}) if operation == "findings" else {}
    comment_id = previous.get("findings_comment_id")
    if operation == "findings":
        if context["reference"]:
            tools.append("update_issue")
        elif previous:
            if not comment_id:
                raise ValueError("Verify the original Bug findings comment before correction")
            tools.append("edit_comment")
        else:
            tools.append("add_comment")
    return dict(
        kind="jira",
        operation=operation,
        **context,
        tools=tools,
        disclosure=disclosure,
        expected=dict(
            visibility=task["destinations"][task["item"]["target"]]["visibility"],
            title=task["item"]["title"],
            comment=comment,
            type=task["item"]["type"],
            links=task.get("prerequisites"),
            body=task.get("checks", {}).get("body"),
            findings=task.get("findings"),
            findings_comment_id=comment_id,
            original_findings=previous.get("findings"),
            question=question,
            status={"start": "In Progress", "transition": "Review", "handoff": "Review"}.get(
                operation
            ),
            pr=task.get("draft", {}).get("pr"),
            head=task.get("checks", {}).get("head"),
        ),
    )


def publication(task: JsonObject, source: str) -> JsonObject:
    stage = task["stage"]
    draft = task.get("draft", {})
    proof = (
        task["verification"]
        if stage == "draft"
        else task["review"]
        if stage == "review-post"
        else task["checks"]["pending"]
    )
    destination = task["implementation"] if stage == "draft" else draft
    item = task["item"]
    if (
        destination["destination"] != item["target"]
        or any(
            destination[field] != item[field]
            for field in ("branch", "push_target", "base")
            if field in item
        )
        or not proof["checks"]
        or any(v != "passed" for v in proof["checks"].values())
        or not set(item["required_checks"]) <= proof["checks"].keys()
    ):
        raise ValueError("Review the approved destination and checks")
    expected = proof["start"]
    if stage == "draft":
        expected = task.get("revision_base", task["implementation"]["start"]) if draft else None
    approval = task["destinations"][item["target"]]
    from .notifications import DISCLOSURE

    return dict(
        kind="publisher",
        operation=stage,
        source=source,
        tested=proof["tested"],
        owner=jobs.current()["owner"],
        jira_site=approval["site"],
        disclosure=DISCLOSURE + "\n\n",
        start=task["implementation"]["start"] if stage == "draft" else proof["start"],
        signing_required=approval["signing_required"],
        signer=approval.get("signer"),
        push_remote=destination["push_remote"],
        expected=expected,
        branch=destination["branch"],
        target=item["target"],
        base=item["base"],
        push_target=item["push_target"],
        pr=draft.get("pr"),
        key=task["issue"]["key"],
    )


def reply(task: JsonObject, publication: JsonObject) -> JsonObject:
    return dict(
        publication,
        kind="reply",
        expected=publication["tested"],
        comment=task.get("review", {}).get("comment"),
        body=task.get("review", {}).get("body"),
        threads=task.get("checks", {}).get("work", {}),
    )


def reconcile(
    run: list[str], permission: JsonObject, *, saved: JsonObject | None = None
) -> str | None:
    tip, _ = publication_history(run, permission, saved=saved)
    return tip


def publication_history(
    run: list[str], permission: JsonObject, *, saved: JsonObject | None = None
) -> tuple[str | None, JsonObject | None]:
    """Check all matching refs and PRs, including closed PRs, and return the tip and match."""
    import json
    import subprocess
    from urllib.parse import quote

    def pages(endpoint: str) -> list[JsonObject]:
        raw = subprocess.check_output(
            run + ["gh", "api", endpoint, "--paginate", "--slurp"], stderr=subprocess.PIPE
        )
        value = json.loads(raw)
        if not value or not all(isinstance(page, list) for page in value):
            raise ValueError("Incomplete GitHub publication history")
        return [item for page in value for item in page]

    p = permission
    if p["push_target"] != p["target"]:
        raw = subprocess.check_output(
            run + ["gh", "api", "repos/" + p["push_target"]], stderr=subprocess.PIPE
        )
        fork = json.loads(raw)
        if (
            fork.get("full_name") != p["push_target"]
            or fork.get("fork") is not True
            or (fork.get("parent") or dict[str, object]()).get("full_name") != p["target"]
        ):
            raise ValueError("Verify the fork parent before publication")
    branch = p["branch"]
    ref = "refs/heads/" + branch
    refs = pages(f"repos/{p['push_target']}/git/matching-refs/heads/{quote(branch)}")
    matching = [item["object"]["sha"] for item in refs if item["ref"] == ref]
    if len(matching) > 1:
        raise ValueError("Ambiguous branch history")
    tip = matching[0] if matching else None
    qualified = quote(p["push_target"].split("/")[0] + ":" + branch)
    matches = pages(f"repos/{p['target']}/pulls?state=all&head={qualified}")
    if len(matches) > 1 or (not matches and (p["pr"] or saved)):
        raise ValueError("Ambiguous or missing PR history")
    if tip != p["tested"] and (saved or tip != p["expected"]):
        raise ValueError("Remote branch changed. Reconcile and retest before Retry")
    if matches:
        pr = matches[0]
        if (
            not tip
            or pr["state"] != "open"
            or pr["head"]["sha"] != tip
            or pr["head"]["repo"]["full_name"] != p["push_target"]
            or pr["head"]["ref"] != branch
            or pr["base"]["repo"]["full_name"] != p["target"]
            or pr["base"]["ref"] != p["base"]
            or ((saved or p["pr"]) and pr["html_url"] != (saved or p["pr"]))
            or (p["operation"] == "draft" and (saved or not p["pr"]) and pr["draft"] is not True)
        ):
            raise ValueError("Wrong PR or branch. Reconcile before writing")
    return tip, matches[0] if matches else None
