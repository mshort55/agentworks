"""Verify and reconcile an owned workspace on the developer's managed gateway."""

from __future__ import annotations

import json
import re
import subprocess
from contextlib import suppress
from copy import copy
from typing import TYPE_CHECKING

from . import openshell, release
from .contracts import is_object
from .hosted import Blocked, require

if TYPE_CHECKING:
    from argparse import Namespace
    from collections.abc import Callable, Iterator

    from .contracts import Config, JsonObject


WORKFLOWS = {
    "push": release.WORKFLOW,
    "workflow_dispatch": release.WORKFLOW,
    "schedule": ".github/workflows/agentworks-watch.yml",
    "workflow_run": ".github/workflows/agentworks-recover.yml",
}


def pages(
    command: list[str], env: dict[str, str] | None, field: str, reason: str
) -> Iterator[JsonObject]:
    seen: set[str] = set()
    page: list[str] = []
    while True:
        try:
            raw = openshell.run(*command, "-o", "json", "--page-size", "100", *page, env=env)
            value = json.loads(raw, object_pairs_hook=openshell.unique)
        except subprocess.CalledProcessError as exc:
            if exc.returncode == 7:
                raise Blocked("network") from None
            raise Blocked(reason) from None
        except (ValueError, OSError, subprocess.SubprocessError):
            raise Blocked(reason) from None
        require(
            is_object(value)
            and isinstance(value.get(field), list)
            and all(is_object(item) for item in value[field]),
            reason,
        )
        yield from value[field]
        token = value.get("next_page_token")
        if token == "":
            return
        if not isinstance(token, str):
            raise Blocked(reason)
        require(
            token not in seen
            and len(seen) < 1000
            and re.fullmatch("[A-Za-z0-9_+/=.:-]{1,4096}", token),
            reason,
        )
        seen.add(token)
        page = ["--page-token", token]


def access(
    binary: str, config: Config | JsonObject, env: dict[str, str], *, target: bool = True
) -> None:
    prefix = [binary, "--gateway", config["gateway"], "--workspace"]
    visible = list(
        pages(
            [binary, "--gateway", config["gateway"], "workspace", "list"],
            env,
            "workspaces",
            "admission",
        )
    )
    require(
        not visible
        or (
            target
            and len(visible) == 1
            and visible[0].get("name") == config["workspace"]
            and visible[0].get("id") == config.get("workspace_id")
            and visible[0].get("status") == "Active"
        ),
        "sharing",
    )
    if target:
        require(visible, "admission")
        list(
            pages(prefix + [config["workspace"], "sandbox", "list"], env, "sandboxes", "admission")
        )
    try:
        denied = subprocess.run(
            prefix + [config["denied_workspace"], "sandbox", "list", "-o", "json"],
            env=env,
            text=True,
            capture_output=True,
            stdin=subprocess.DEVNULL,
            timeout=30,
        )
    except (OSError, subprocess.SubprocessError):
        raise Blocked("network") from None
    error = denied.stderr.strip()
    require(denied.returncode != 7, "network")
    require(error != "Unauthenticated", "worker-account")
    # The CLI wraps tonic's status at the terminal width. A policy or
    # interceptor failure can carry this same code without proving isolation.
    error = re.sub(r"(?<=-)\n\s*[│|]\s*", "", error)
    error = re.sub(r"\n\s*[│|]\s*", " ", error)
    code = "The caller does not have permission to execute the specified operation"
    detail = "not a member of workspace '" + config["denied_workspace"] + "'"
    status = re.fullmatch(
        r"Error:\s*[×x]\s*code: '([^']+)', message: " + r'"([^"]+)"(?:, metadata: .*)?', error
    )
    explicit = status and status[1] == code and status[2].split(";", 1)[0] == detail
    require(
        denied.returncode == 1
        and not denied.stdout.strip()
        and (error == "PermissionDenied" or explicit),
        "admission",
    )


def workspaces(
    command: list[str], env: dict[str, str], config: JsonObject, *, review: bool = False
) -> bool:
    rows: dict[str, JsonObject] = {}
    for data in pages(command + ["workspace", "list"], env, "workspaces", "workspace"):
        require(
            is_object(data)
            and isinstance(data.get("name"), str)
            and data["name"] not in rows
            and isinstance(data.get("id"), str)
            and re.fullmatch(r"[A-Za-z0-9_.-]{1,128}", data["id"]),
            "workspace",
        )
        rows[data["name"]] = data
    control = rows.get(config["denied_workspace"])
    if not control:
        raise Blocked("workspace")
    require(
        control.get("status") == "Active"
        and control["id"] == config.get("denied_workspace_id", control["id"]),
        "workspace",
    )
    config["denied_workspace_id"] = control["id"]
    current = rows.get(config["workspace"])
    if not current:
        require("workspace_id" not in config, "workspace")
        config["workspace_mode"] = "managed"
        return False
    labels = current.get("labels", {})
    if review and "workspace_mode" not in config and not labels:
        config["workspace_mode"] = "existing"
    managed = config.get("workspace_mode") == "managed"
    require(
        is_object(labels)
        and (
            labels.get("agentworks-installation") == config["installation"]
            if managed
            else not labels and config.get("workspace_mode") == "existing"
        ),
        "workspace",
    )
    version = current.get("resource_version")
    require(
        type(version) is int
        and version > 0
        and config.get("workspace_version", version) == version,
        "workspace",
    )
    config["workspace_version"] = version
    require(
        current.get("status") == "Active"
        and current["id"] != control["id"]
        and current["id"] == config.get("workspace_id", current["id"]),
        "workspace",
    )
    config["workspace_id"] = current["id"]
    return True


def member(command: list[str], env: dict[str, str], config: JsonObject) -> bool:
    members = list(
        pages(command + ["list", "--workspace", config["workspace"]], env, "members", "workspace")
    )
    if not members:
        return False
    require(
        len(members) == 1
        and members[0].get("subject") == config["principal"]
        and members[0].get("role") == "user",
        "sharing",
    )
    return True


def inspect(
    args: Namespace, config: JsonObject, admin: dict[str, str], result: JsonObject
) -> tuple[bool, bool]:
    command = [args.openshell, "--gateway", args.gateway]
    present = workspaces(command, admin, config, review=True)
    granted = present and member(command + ["workspace", "member"], admin, config)
    require(granted or config["workspace_mode"] == "managed", "sharing")
    access(args.openshell, config, args.worker_env, target=granted)
    result["steps"].update(
        workspace="verified" if present else "create",
        membership="verified" if granted else "grant" if present else "pending",
        admission="verified" if granted else "pending",
    )
    return present, granted


def ensure(
    args: Namespace,
    config: JsonObject,
    admin: dict[str, str],
    state: JsonObject,
    save: Callable[[], None],
    result: JsonObject,
) -> None:
    from . import providers

    def change(*cmd: str) -> None:
        save()
        # An interrupted response needs the same independent readback.
        with suppress(OSError, subprocess.SubprocessError, ValueError):
            openshell.run(*command, *cmd, env=admin)

    command = [args.openshell, "--gateway", args.gateway]
    if not workspaces(command, admin, config):
        change(
            "workspace",
            "create",
            "--name",
            args.workspace,
            "--label",
            "agentworks-installation=" + config["installation"],
            "-o",
            "json",
        )
        require(workspaces(command, admin, config), "propagation")
        save()
    members = command + ["workspace", "member"]
    if not member(members, admin, config):
        require(config["workspace_mode"] == "managed", "sharing")
        # Do not give the worker access to a workspace containing unrelated providers.
        preview = copy(args)
        preview.plan = True
        providers.ensure(preview, config, admin, state, save, result)
        change(
            "workspace",
            "member",
            "add",
            "--workspace",
            args.workspace,
            "--subject",
            config["principal"],
            "--role",
            "user",
        )
        require(member(members, admin, config), "propagation")
    access(args.openshell, config, args.worker_env)
    config["providers"] = providers.ensure(args, config, admin, state, save, result)
    require(workspaces(command, admin, config) and member(members, admin, config), "workspace")
