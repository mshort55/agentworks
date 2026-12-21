"""Check independently reviewed, time-limited observations in the protected environment."""

from __future__ import annotations

import json
import os
import re
import time
from hashlib import sha256
from typing import TYPE_CHECKING

from . import hosted, openshell, sandbox
from .contracts import is_object

if TYPE_CHECKING:
    from collections.abc import Iterable

    from .contracts import Config, JsonObject
    from .github import Repository


PROBE = ("gateway", "workflow", "read-only")
COMMON = PROBE + ("plan",)
DELIVERY = COMMON + (
    "coding",
    "publisher",
    "reply",
    "promotion",
    "jira",
    "close",
    "rerun",
    "notice",
    "transfer",
)
# A network error, startup failure or skipped request is never a denial.
DENIALS = {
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
    "coding": ["github-write", "jira-write", "sibling", "protected-file", "provider-change"],
    "publisher": ["other-branch", "untested-commit", "stale-approval", "hooks"],
    "jira": ["other-operation", "other-project", "other-issue", "unexpected-state"],
    "transfer": ["other-bearer", "active-writer", "other-commit"],
}


def digest(value: object) -> bool | re.Match[str] | None:
    return isinstance(value, str) and re.fullmatch("[a-f0-9]{64}", value)


def scope(config: Config, pin: str, cli: str, generation: int) -> JsonObject:
    return dict(
        release=pin,
        cli=cli,
        version=openshell.VERSION,
        generation=generation,
        providers=sandbox.digest(config["providers"]),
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


def fresh(item: JsonObject, now: float) -> bool:
    return (
        type(item.get("observed")) is int
        and type(item.get("expires")) is int
        and 0 < item["observed"] <= now < item["expires"] <= item["observed"] + 86400
    )


def inspect(repo: Repository, config: Config, pin: str) -> tuple[dict[str, JsonObject], JsonObject]:
    """Each release has its own review, including any still-restorable release."""
    now = time.time()
    try:
        approved = json.loads(
            repo.protected("AGENTWORKS_CONTROLS"), object_pairs_hook=openshell.unique
        )[pin]
        if not digest(pin) or not digest(approved):
            raise ValueError
        raw = repo.read(f"setup/evidence/{pin}.json")[0]
        if not raw or sha256(raw).hexdigest() != approved:
            raise ValueError
        evidence: JsonObject = json.loads(raw, object_pairs_hook=openshell.unique)
        cli = evidence["scope"]["cli"]
        generation = evidence["scope"]["generation"]
        if (
            not digest(cli)
            or type(generation) is not int
            or generation <= 0
            or evidence["scope"] != scope(config, pin, cli, generation)
            or (os.getenv("GITHUB_EVENT_NAME") and cli != os.getenv("AGENTWORKS_CLI_SHA256"))
            or type(evidence["account_expires"]) is not int
            or now >= evidence["account_expires"]
            or not is_object(evidence["checks"])
        ):
            raise ValueError
    except (hosted.Blocked, KeyError, TypeError, ValueError, RuntimeError):
        evidence = {"checks": {}}
    checks: dict[str, JsonObject] = {}
    fingerprints: set[str] = set()
    for key in DELIVERY:
        check = checks[key] = dict(
            status="blocked",
            responsible="administrator",
            next_action=hosted.REMEDIES["qualification"],
        )
        item = evidence["checks"].get(key)
        if not is_object(item):
            continue
        second = item.get("readback")
        if (
            item.get("scope") != sandbox.digest(evidence["scope"])
            or not fresh(item, now)
            or (
                is_object(second)
                and (not fresh(second, now) or second["observed"] < item["observed"])
            )
        ):
            check["status"] = "stale"
            continue
        refusals = DENIALS.get(key, ["other-operation", "other-pr", "other-head"])
        if (
            item.get("allowed") != key
            or item.get("denied") != dict.fromkeys(refusals, "refused")
            or item.get("cleanup") != "removed"
            or item.get("isolation") != "enforced"
            or item.get("running_image") != config["image"]
            or not digest(item.get("observation"))
            or type(item.get("observer")) is not int
            or item["observer"] <= 0
            or not is_object(second)
            or type(second.get("observer")) is not int
            or second["observer"] <= 0
            or second["observer"] == item["observer"]
            or not digest(second.get("observation"))
            or second["observation"] == item["observation"]
            or any(
                second.get(field) != item[field]
                for field in ("scope", "running_image", "allowed", "denied", "cleanup", "isolation")
            )
        ):
            continue
        pair = {item["observation"], second["observation"]}
        if fingerprints.isdisjoint(pair):
            fingerprints.update(pair)
            check.update(
                status="verified",
                proof=item["observation"],
                readback=second["observation"],
                next_action="None",
            )
    return checks, evidence


def require(repo: Repository, config: Config, pin: str, required: Iterable[str]) -> JsonObject:
    checks, evidence = inspect(repo, config, pin)
    hosted.require(all(checks[key]["status"] == "verified" for key in required), "qualification")
    return evidence
