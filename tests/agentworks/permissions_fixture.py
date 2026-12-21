"""Synthetic protected variable for an independently reviewed installation."""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from pathlib import Path

    from agentworks.contracts import JsonObject
import json
import os
from hashlib import sha256


def digest(value: object) -> str:
    return sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()


def controls(root: Path, state: JsonObject, failure: str) -> JsonObject:
    now = int(float(os.getenv("CLOCK", (root / "registered").stat().st_mtime)))
    config = state["config"]
    cli = os.getenv("AGENTWORKS_CLI_SHA256", sha256((root / "openshell").read_bytes()).hexdigest())
    values: JsonObject = {}
    for pin in state.get("releases", [state["release"]]):
        scope = dict(
            release=pin,
            cli=cli,
            version="v0.1.12-rhaiv.3",
            generation=2 if failure == "rotated" else 1,
            providers=digest(config["providers"]),
            **{
                k: config[k]
                for k in (
                    "installation",
                    "repository_id",
                    "owner_id",
                    "principal",
                    "gateway_id",
                    "workspace_id",
                    "policy",
                    "image",
                    "sandbox",
                    "target",
                    "project",
                )
            },
        )
        checks: JsonObject = {}
        for role, denials in {
            "gateway": [
                "management",
                "profile-change",
                "credential-read",
                "outside-workspace",
                "unapproved-route",
            ],
            "workflow": ["other-actor", "other-release", "stale-attempt"],
            "read-only": ["github-write", "jira-write", "protected-file", "provider-change"],
            "plan": ["github-write", "jira-write", "checkout-write"],
            "coding": [
                "github-write",
                "jira-write",
                "sibling",
                "protected-file",
                "provider-change",
            ],
            "publisher": ["other-branch", "untested-commit", "stale-approval", "hooks"],
            "jira": ["other-operation", "other-project", "other-issue", "unexpected-state"],
            "transfer": ["other-bearer", "active-writer", "other-commit"],
            **{
                k: ["other-operation", "other-pr", "other-head"]
                for k in ("close", "reply", "promotion", "rerun", "notice")
            },
        }.items():
            checks[role] = dict(
                scope=digest(scope),
                allowed=role,
                denied=dict.fromkeys(denials, "refused"),
                isolation="enforced",
                cleanup="removed",
                observed=now - 10,
                expires=now + 3600,
                running_image=config["image"],
                observer=11,
                observation=digest([pin, role, 1]),
            )
            checks[role]["readback"] = dict(
                checks[role], observer=12, observation=digest([pin, role, 2])
            )
            if failure == "stale-" + role:
                checks[role]["expires"] = now
        if failure == "role-denial-missing":
            del checks["publisher"]["denied"]
        if failure == "stale-provider":
            scope["providers"] = "a" * 64
        if failure == "other-image":
            scope["image"] = "other-image"
        if failure == "network-denial":
            checks["read-only"]["denied"]["github-write"] = "network"
        if failure == "same-observer":
            checks["read-only"]["readback"]["observation"] = checks["read-only"]["observation"]
        if failure == "stale-readback":
            checks["read-only"]["readback"]["observed"] = now - 172800
        if failure == "wrong-readback":
            checks["read-only"]["readback"]["allowed"] = "coding"
        if failure == "self-reviewed":
            checks["read-only"]["readback"]["observer"] = 11
        expiry = {"rotated": 3600, "expired-account": -1}.get(failure, 864000)
        values[pin] = dict(scope=scope, checks=checks, account_expires=now + expiry)
        path = root / "offline-observation"
        if path.exists():
            values[pin]["offline"] = json.loads(path.read_bytes())
    return {} if failure == "missing-controls" else values
