"""Only explicit Playground commands may call GitHub."""

from __future__ import annotations

import base64
import json
import re
import subprocess
from typing import TYPE_CHECKING, Literal, overload

if TYPE_CHECKING:
    from agentworks.contracts import JsonObject


REPO = "dev/agentworks-playground"
API = "repos/" + REPO
RECORD = API + "/contents/.agentworks-reservation.json"


def require(ok: object, reason: str) -> None:
    if not ok:
        raise ValueError(reason)


@overload
def gh(
    endpoint: str,
    method: str = "GET",
    body: object = None,
    *,
    optional: Literal[False] = False,
    pages: Literal[True],
) -> list[JsonObject]: ...
@overload
def gh(
    endpoint: str,
    method: str = "GET",
    body: object = None,
    *,
    optional: Literal[False] = False,
    pages: Literal[False] = False,
) -> JsonObject: ...
@overload
def gh(
    endpoint: str,
    method: str = "GET",
    body: object = None,
    *,
    optional: bool,
    pages: Literal[False] = False,
) -> JsonObject | None: ...
def gh(
    endpoint: str,
    method: str = "GET",
    body: object = None,
    *,
    optional: bool = False,
    pages: bool = False,
) -> JsonObject | list[JsonObject] | None:
    import os
    from pathlib import Path

    require("PLAYGROUND_DOUBLE" in os.environ, "Controlled Playground services only.")
    cmd = [
        str(Path(__file__).with_name("controlled.py")),
        "api",
        endpoint,
        "--hostname",
        "github.com",
        "-X",
        method,
    ]
    if body is not None:
        cmd.extend(["--input", "-"])
    if pages:
        cmd.extend(["--paginate", "--slurp"])
    result = subprocess.run(cmd, input=json.dumps(body), capture_output=True, text=True, timeout=60)
    if result.returncode:
        if optional and "(HTTP 404)" in result.stderr:
            return None
        raise ValueError(
            f"Cannot verify {method} {endpoint}. Inspect permissions and reconcile before retry."
        )
    value = json.loads(result.stdout or "null")
    return [row for page in value for row in page] if pages else value


def identity(create: bool = False) -> JsonObject:
    user = gh("user")
    require(user["login"] == "dev", "Use the approved GitHub owner.")
    repo = gh(API, optional=create)
    if repo is None:
        gh("user/repos", "POST", dict(name=REPO.split("/")[1], private=True, auto_init=True))
        repo = gh(API)
        repo["created"] = True
    require(
        repo["full_name"] == REPO
        and repo["owner"]["id"] == user["id"]
        and repo["owner"]["login"] == user["login"]
        and repo["private"] is True
        and repo["fork"] is False
        and repo["permissions"]["admin"] is True
        and repo["allow_auto_merge"] is False,
        "Require the private standalone manual-merge Playground.",
    )
    return repo


def load() -> tuple[JsonObject, str | None]:
    record = gh(RECORD, optional=True)
    if not record:
        return {}, None
    return json.loads(base64.b64decode(record["content"])), record["sha"]


def save(record: JsonObject, sha: str | None) -> bool:
    body = dict(
        message="Record Playground reservation",
        content=base64.b64encode(json.dumps(record, sort_keys=True).encode()).decode(),
    )
    if sha:
        body.update(sha=sha)
    try:
        gh(RECORD, "PUT", body)
    except ValueError:
        # Includes a lost receipt. Never replay a conditional mutation blindly.
        if load()[0] != record:
            return False
    return load()[0] == record


VERSION = "agentworks-playground-v1"


def files() -> dict[str, str]:
    from pathlib import Path

    root = Path(__file__).parent / "v1"
    selected = (
        "AGENTS.md",
        ".github/pull_request_template.md",
        ".github/workflows/test.yml",
        ".coderabbit.yaml",
        "index.html",
        "tasks.py",
        "test_tasks.py",
        "ui.mjs",
        "test_ui.mjs",
    )
    require(
        all((root / name).resolve() == root / name for name in selected),
        "Restore original fixture paths.",
    )
    return {name: (root / name).read_text() for name in selected}


def verify_tree(ref: str, main: bool = False) -> None:
    import hashlib

    tree = gh(API + "/git/trees/" + ref + "?recursive=1")
    observed = {
        row["path"]: (row["mode"], row["sha"]) for row in tree["tree"] if row["type"] != "tree"
    }
    if main:
        observed.pop(".agentworks-reservation.json", None)
    expected = {}
    for path, content in files().items():
        blob = content.encode()
        expected[path] = ("100644", hashlib.sha1(f"blob {len(blob)}\0".encode() + blob).hexdigest())
    require(
        not tree["truncated"] and observed == expected,
        "Unexpected Playground files. Inspect without modifying.",
    )


def provision(repo: JsonObject) -> str:
    default = repo["default_branch"]
    if repo.get("created"):
        parent = gh(API + "/git/ref/heads/" + default)["object"]["sha"]
        tree = gh(
            API + "/git/trees",
            "POST",
            dict(
                tree=[
                    dict(path=name, mode="100644", type="blob", content=value)
                    for name, value in files().items()
                ]
            ),
        )
        commit = gh(
            API + "/git/commits", "POST", dict(message=VERSION, parents=[parent], tree=tree["sha"])
        )
        gh(API + "/git/refs/heads/" + default, "PATCH", dict(sha=commit["sha"], force=False))
        gh(API + "/git/refs", "POST", dict(ref="refs/tags/" + VERSION, sha=commit["sha"]))
    sha = gh(API + "/git/ref/tags/" + VERSION)["object"]["sha"]
    verify_tree(sha)
    verify_tree(default, main=True)
    require(gh(API + "/actions/permissions")["enabled"] is True, "Enable Actions.")
    apps = gh("user/installations")["installations"]
    require(
        any(
            app["app_slug"] == "coderabbitai"
            and not app["suspended_at"]
            and any(
                r["id"] == repo["id"]
                for r in gh(f"user/installations/{app['id']}/repositories")["repositories"]
            )
            for app in apps
        ),
        "Verify the CodeRabbit installation on the private Playground.",
    )
    return sha


def base(record: JsonObject, setup: bool = False) -> None:
    ref = record["base"]
    endpoint = API + "/git/ref/heads/" + ref
    current = gh(endpoint, optional=setup)
    if not current and setup:
        require(load()[0] == record, "Stale base owner.")
        gh(API + "/git/refs", "POST", dict(ref="refs/heads/" + ref, sha=record["start"]))
        current = gh(endpoint)
    require(
        current is not None and current["object"]["sha"] == record["start"],
        "Run base changed. Reconcile before continuing.",
    )
    protection = API + "/branches/" + ref.replace("/", "%2F") + "/protection"
    rules = gh(protection, optional=setup)
    required = ["tasks", "CodeRabbit"]
    if rules is None and setup:
        require(load()[0] == record, "Stale base owner.")
        gh(
            protection,
            "PUT",
            dict(
                required_status_checks=dict(strict=True, contexts=required),
                enforce_admins=True,
                required_pull_request_reviews=None,
                restrictions=None,
                allow_deletions=False,
                allow_force_pushes=False,
            ),
        )
        rules = gh(protection)
    require(
        rules is not None
        and rules["enforce_admins"]["enabled"]
        and rules["required_status_checks"]["strict"]
        and set(required) <= set(rules["required_status_checks"]["contexts"])
        and not rules["allow_deletions"]["enabled"]
        and not rules["allow_force_pushes"]["enabled"],
        "Verify mandatory tasks and CodeRabbit checks and manual merge on this run base.",
    )
    queue = gh(API + "/rules/branches/" + ref.replace("/", "%2F"), pages=True)
    require(
        not any(rule["type"] == "merge_queue" for rule in queue),
        "Remove merge queue for this base.",
    )


def pulls(record: JsonObject, claim: JsonObject) -> JsonObject:
    from urllib.parse import quote

    name = claim["branch"]
    rows = gh(API + "/pulls?state=all&head=" + quote("dev:" + name, safe=""), pages=True)
    require(len(rows) <= 1, "Ambiguous open or closed PRs. Pause this assignment.")
    if not rows:
        require(not claim.get("pr"), "Missing previously observed PR.")
        return {}
    (row,) = rows
    require(
        row["head"]["repo"]["full_name"] == row["base"]["repo"]["full_name"] == REPO
        and row["head"]["ref"] == name
        and row["base"]["ref"] == record["base"]
        and row["state"] == "open"
        and row["auto_merge"] is None
        and row["html_url"] == f"https://github.com/{REPO}/pull/{row['number']}"
        and row["html_url"] == claim.get("pr", row["html_url"]),
        "Reconcile PR state and destination.",
    )
    return dict(pr=row["html_url"], head=row["head"]["sha"], draft=row["draft"])


def automated(run: JsonObject, scenario: str, claim: JsonObject) -> JsonObject:
    """The approved submission digest identifies the Actions receipt even when the reply was lost."""
    digest = claim["submission"]
    data = gh("repos/dev/agentworks-actions/contents/runs/" + digest + ".json", optional=True)
    if data is None:
        require(not claim.get("delivery"), "Missing saved delivery. Do not resubmit.")
        return {}
    record = json.loads(base64.b64decode(data["content"]))
    require(re.fullmatch("[a-f0-9]{64}", digest), "Invalid receipt.")
    if record.get("stage") == "queued" and record.get("run") == digest:
        return dict(delivery=digest)
    require(
        record["run"] == digest
        and record["playground"] == dict(run=run["run"], scenario=scenario, base=run["base"]),
        "Unexpected Actions receipt.",
    )
    found = dict(delivery=digest)
    if record.get("stage") == "handoff" and record["status"] == "complete":
        found.update(handoff=record["handoff"]["pr"], tested=record["handoff"]["tested"])
    if "reference" in record:
        require(
            re.fullmatch("agentworks-[0-9a-f]{32}", record["reference"]),
            "Invalid creation reference.",
        )
        found.update(reference=record["reference"])
    if "issue" in record:
        found.update(issue=record["issue"]["key"])
    return found


def current_checks(head: str) -> None:
    runs = gh(API + "/commits/" + head + "/check-runs")["check_runs"]
    status = gh(API + "/commits/" + head + "/status")["statuses"]
    for name, app in (("tasks", "github-actions"), ("CodeRabbit", "coderabbitai")):
        matching = [row for row in runs if row["name"] == name and row["app"]["slug"] == app]
        if name == "CodeRabbit" and not matching:
            matching = [
                item
                for item in status
                if item["context"] == name and item["creator"]["login"] == "coderabbitai[bot]"
            ]
            require(
                len(matching) == 1
                and matching[0]["state"] == "success"
                and matching[0]["description"].lower() == "review completed",
                "Missing completed CodeRabbit review.",
            )
        else:
            require(
                len(matching) == 1
                and matching[0]["head_sha"] == head
                and matching[0]["conclusion"] == "success"
                and (
                    name == "tasks" or matching[0]["output"]["title"].lower() == "review completed"
                ),
                "Missing required current check " + name,
            )
