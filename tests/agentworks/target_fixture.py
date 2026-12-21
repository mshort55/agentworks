"""Owner-maintained GitHub environment variables and independent branch settings."""

from __future__ import annotations

import time
from typing import TYPE_CHECKING
from urllib.parse import unquote

if TYPE_CHECKING:
    from pathlib import Path

    from agentworks.contracts import JsonObject


PLAYGROUND = "dev/agentworks-playground"
IDS = {"team/app": 120, "dev/app": 121, "team/site": 122, PLAYGROUND: 123}


def missing(home: Path, target: str) -> str | None:
    path = home / "target-fault"
    if path.exists():
        name, failure = path.read_text().split()
        if name == target:
            return failure


def evidence(home: Path, state: JsonObject, fault: str) -> JsonObject:
    config = state["config"]
    signer = home / "require-signer"
    if (home / "revoke-approval").exists():
        import json

        if any(
            json.loads(path.read_bytes())["stage"] == "draft"
            for path in (home / "checkout/runs").glob("*.json")
        ):
            fault = "stale-proof"
    targets: list[JsonObject] = []
    for target, push, base, project in [
        ("team/app", "dev/app", "main", "ENG"),
        ("team/site", "team/site", "stable", "UI"),
        (PLAYGROUND, PLAYGROUND, "acceptance/first", "LAB"),
        (PLAYGROUND, PLAYGROUND, "acceptance/second", "LAB"),
    ]:
        issue = missing(home, target)
        item = dict(
            target=target,
            source_id=IDS[target],
            push_target=push,
            push_id=IDS[push],
            base=base,
            project=project,
            site="https://jira.invalid",
            security=dict(id="90001", name="Internal"),
            github=[] if issue == "access" else ["read", "push", "pr"],
            jira=[] if issue == "project" else ["mcp", "issue", "transition", "comment", "link"],
            identity="other" if issue == "identity" else "dev",
            tools={} if issue == "tools" else config["tools"],
            signing_required=signer.exists() or issue == "signing",
            signer=signer.read_text() if signer.exists() else None,
            manual_merge=issue != "manual",
            bot=fault == "bot",
        )
        if target == PLAYGROUND:
            item.update(
                authorized_assignment=True,
                playground=dict(run=base.split("/")[1], scenario="automated-api", base=base),
            )
        targets.append(item)
    now = int(time.time())
    return dict(
        installation="other" if fault == "different-installation" else config["installation"],
        owner=11,
        repository=22,
        releases=list(state["releases"]),
        image=config["image"],
        observed=now - 1,
        expires=now if fault == "stale-proof" else now + 3600,
        targets=targets,
        transfer=dict(
            domain="services.invalid",
            private_https=missing(home, "team/app") != "transfer",
            safe_restart=True,
            secret_stdin=True,
            cross_bearer="denied",
            management="denied",
            credential_logging="absent",
        ),
    )


def metadata(home: Path, path: str, fault: str) -> JsonObject | list[list[JsonObject]] | None:
    target = "/".join(path.split("/")[1:3])
    if target not in IDS:
        return
    if "/rules/branches/" in path:
        rules = [] if fault == "no-review" else [dict(type="pull_request")]
        if fault == "queue":
            rules.append(dict(type="merge_queue"))
        return [[], rules]
    if "/branches/" in path:
        return dict(
            name=unquote(path.split("/branches/")[1]), protected=missing(home, target) != "base"
        )
    if path == "repos/" + target:
        parent = "other/app" if missing(home, "team/app") == "parent" else "team/app"
        return dict(
            full_name=target,
            id=0 if fault == "wrong-source-id" else IDS[target],
            owner=dict(login=target.split("/")[0], id=11 if target.startswith("dev/") else 12),
            private=True,
            archived=False,
            disabled=False,
            allow_auto_merge=fault == "auto-merge",
            fork=target == "dev/app",
            parent=dict(id=120, full_name=parent),
        )
