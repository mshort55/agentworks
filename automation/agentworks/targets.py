"""Read-only policy and destination checks shared by the laptop and installed jobs."""

from __future__ import annotations

import base64
import json
import re
import subprocess
import time
from typing import TYPE_CHECKING
from urllib.parse import quote

from . import hosted, results
from .contracts import Destination, is_object
from .github import Repository, api
from .intake import PLAYGROUND, PLAYGROUND_PROJECT, jira_project
from .openshell import unique

if TYPE_CHECKING:
    from collections.abc import Mapping

    from .contracts import Config, JsonObject
    from .intake import Playground, Selection


def evidence(config: Mapping[str, object], release: str) -> JsonObject:
    owner = config["owner"]
    if not isinstance(owner, str):
        raise ValueError("Invalid owner")
    raw = Repository(owner).protected("AGENTWORKS_TARGETS")
    value = json.loads(raw, object_pairs_hook=unique)
    if (
        value["installation"] != config["installation"]
        or value["owner"] != config["owner_id"]
        or value["repository"] != config["repository_id"]
        or value["image"] != config["image"]
        or not isinstance(value["releases"], list)
        or release not in value["releases"]
        or type(value["observed"]) is not int
        or type(value["expires"]) is not int
        or not 0 < value["observed"] <= time.time() < value["expires"]
    ):
        raise ValueError("Refresh the protected target evidence")
    return value


def transfer(config: Mapping[str, object]) -> JsonObject:
    """Check the private network and isolation evidence for the installed Worker."""
    from . import release

    try:
        pin = release.pin(release.bundle(config, installed=True))
        return transfer_proof(evidence(config, pin))
    except (KeyError, TypeError, hosted.Blocked):
        raise ValueError("Verify private transfer evidence") from None


def transfer_proof(record: JsonObject) -> JsonObject:
    try:
        proof = record["transfer"]
        if (
            re.fullmatch(r"[a-z0-9-]+(?:\.[a-z0-9-]+)+", proof["domain"])
            and all(proof[key] is True for key in ("private_https", "secret_stdin", "safe_restart"))
            and proof["cross_bearer"] == "denied"
            and proof["management"] == "denied"
            and proof["credential_logging"] == "absent"
        ):
            return {
                k: proof[k] for k in ("domain", "private_https", "secret_stdin", "safe_restart")
            }
    except (KeyError, TypeError, ValueError, hosted.Blocked):
        pass
    raise ValueError(
        "Verify private transfer access, credential isolation and safe restart before publishing"
    )


def ed25519(signer: object) -> bool:
    if not isinstance(signer, str) or not re.fullmatch("ssh-ed25519 [a-zA-Z0-9+/]{68}", signer):
        return False
    return base64.b64decode(signer.split()[1], validate=True).startswith(
        b"\x00\x00\x00\x0bssh-ed25519\x00\x00\x00 "
    )


def inspect(
    config: Config, release: str, digest: str, target: str, playground: Playground | None = None
) -> Destination:
    def require(condition: object, remedy: str) -> None:
        if not condition:
            raise ValueError(f"{target} — {remedy}.")

    try:
        proof = evidence(config, release)
        (value,) = [
            item
            for item in proof["targets"]
            if item["target"] == target and item.get("playground") == playground
        ]
        push, base = value["push_target"], value["base"]
        if not results.repository(push) or not results.repository(target):
            raise ValueError
        source = api("repos/" + target, audit=True)
        destination = source if push == target else api("repos/" + push, audit=True)
    except (ValueError, RuntimeError, KeyError, TypeError, hosted.Blocked):
        raise ValueError(
            f"{target} — verify the approved grant and manual merge evidence for this installation."
        ) from None

    domain = transfer_proof(proof)["domain"]
    require(
        source.get("full_name") == target
        and source.get("id") == value.get("source_id")
        and destination.get("full_name") == push
        and destination.get("id") == value.get("push_id")
        and all(
            repo.get("archived") is False and repo.get("disabled") is False
            for repo in (source, destination)
        )
        and value.get("github") == ["read", "push", "pr"],
        "grant repository read, approved push and PR access",
    )
    require(
        push == target
        or (
            destination.get("fork") is True
            and (destination.get("parent") or dict[str, object]()).get("full_name") == target
            and destination["parent"].get("id") == source["id"]
        ),
        "verify the push repository is a fork of the approved source",
    )
    require(
        isinstance(base, str)
        and not subprocess.run(
            ["git", "check-ref-format", "refs/heads/" + base], capture_output=True
        ).returncode,
        "confirm the approved base branch and its read access",
    )
    try:
        ref = quote(base, safe="")
        branch = api(f"repos/{target}/branches/{ref}", audit=True)
        rules = api(f"repos/{target}/rules/branches/{ref}", pages=True, audit=True)
        kinds = {rule["type"] for rule in rules}
    except (RuntimeError, TypeError, KeyError, ValueError):
        raise ValueError(f"{target} — verify the approved base and manual merge rules.") from None
    require(
        branch.get("name") == base and branch.get("protected") is True,
        "confirm the approved base branch and its read access",
    )
    project, site = value.get("project"), value.get("site")
    security = value.get("security")
    require(
        is_object(security)
        and isinstance(security.get("id"), str)
        and re.fullmatch("[1-9][0-9]*", security["id"])
        and isinstance(security.get("name"), str)
        and security["name"].strip(),
        "confirm the Jira security level and ID in the approved target grant",
    )
    require(
        jira_project(project)
        and site == config["jira_site"]
        and value.get("jira") == ["mcp", "issue", "transition", "comment", "link"],
        "verify Jira MCP project visibility and issue, transition, link and comment grants",
    )
    if target.lower() == PLAYGROUND.lower() or playground is not None:
        require(
            target == PLAYGROUND
            and bool(playground)
            and (source.get("owner") or dict[str, object]()).get("login") == config["owner"]
            and (source.get("owner") or dict[str, object]()).get("id") == config["owner_id"]
            and target.split("/")[0] == config["owner"]
            and base == playground["base"]
            and project == PLAYGROUND_PROJECT
            and push == target
            and source.get("private") is True
            and value.get("authorized_assignment") is True,
            "verify the private Playground reservation, base rules, scenario and Playground assignment",
        )
    require(
        value.get("tools") == config["tools"], "qualify the required toolchain in the pinned image"
    )
    require(value.get("identity") == config["owner"], "verify the approved commit identity")
    signing, signer = value.get("signing_required"), value.get("signer")
    require(
        type(signing) is bool
        and (signing or "required_signatures" not in kinds)
        and (ed25519(signer) if signing else signer is None),
        "configure protected signing for this repository",
    )
    require(
        value.get("manual_merge") is True
        and value.get("bot") is False
        and source.get("allow_auto_merge") is False
        and "merge_queue" not in kinds
        and "pull_request" in kinds,
        "verify manual merge on this base and disable automatic merges, queues and merge bots",
    )
    return Destination(
        transfer_domain=domain,
        push_target=push,
        base=base,
        project=project,
        site=site,
        signing_required=signing,
        signer=signer,
        visibility=security["id"],
        security_level=security["name"],
        source_id=source["id"],
        push_id=destination["id"],
        selection=digest,
    )


def approve(
    config: Config, release: str, digest: str, selection: Selection
) -> dict[str, Destination]:
    return {
        target: inspect(config, release, digest, target, selection.get("playground"))
        for target in selection["targets"]
    }


def recheck(config: Config, record: JsonObject, target: str | None = None) -> None:
    for name in [target] if target else record["targets"]:
        current = inspect(
            config,
            record["release"],
            record.get("digest", record["run"]),
            name,
            record.get("playground"),
        )
        if current != record.get("destinations", {}).get(name):
            raise ValueError(
                f"{name} — destination changed. Restore approved settings or revise the plan."
            )


def validate_plan(record: JsonObject, item: JsonObject) -> None:
    if scope := record.get("playground"):
        branch = f"change/{scope['run']}/{scope['scenario']}"
        if (
            "key" in item
            or item.get("branch", branch) != branch
            or not item["title"].startswith("[agentworks Playground] ")
        ):
            raise ValueError("Require a new marked issue and the reserved Playground branch")
        item["branch"] = branch
    destination = record["destinations"][item["target"]]
    if any(item[k] != destination[k] for k in ("base", "push_target")) or (
        "key" in item and not item["key"].startswith(destination["project"] + "-")
    ):
        raise ValueError(
            "Reconcile the plan's base, push destination and Jira project before Retry"
        )
