"""Inspect the developer's private repository before provisioning a hosted release."""

from __future__ import annotations

import json
import os
import re
import subprocess
import tempfile
import uuid
from contextlib import suppress
from copy import copy
from hashlib import sha256
from pathlib import Path
from typing import TYPE_CHECKING, cast

from . import image, openshell, providers, provision, release, sandbox, watchers, worker
from .github import Repository, api
from .hosted import REMEDIES, Blocked, require
from .intake import jira_project

if TYPE_CHECKING:
    from argparse import Namespace
    from collections.abc import Callable

    from .contracts import Config, JsonObject


def preflight(args: Namespace, result: JsonObject) -> tuple[Repository, JsonObject | None]:
    try:
        auth = subprocess.run(
            ["gh", "api", "user", "--include"],
            text=True,
            capture_output=True,
            stdin=subprocess.DEVNULL,
            timeout=30,
        )
    except FileNotFoundError:
        raise Blocked("login") from None
    require(auth.returncode == 0, "login")
    headers, _, body = auth.stdout.partition("\n\n")
    user = json.loads(body)
    owner = user["login"]
    require(
        user["type"] == "User"
        and re.fullmatch("[A-Za-z0-9-]{1,39}", owner)
        and type(user["id"]) is int,
        "login",
    )
    result.update(observed=dict(login=owner, owner_id=user["id"]))
    require(args.github_user in (None, owner), "identity")
    grants = re.search("^x-oauth-scopes: (.+)$", headers, flags=re.I | re.M)
    require(grants and {"repo", "workflow"} <= set(grants[1].split(", ")), "grants")
    result["steps"]["login"] = "verified"
    repo = Repository(owner)
    return repo, api(repo.root, optional=True)


def save(path: Path, state: JsonObject) -> None:
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(mode="w", dir=path.parent, delete=False) as out:
        json.dump(state, out, sort_keys=True)
    os.replace(out.name, path)


def create(repo: Repository, path: Path, state: JsonObject, args: Namespace) -> JsonObject:
    require(args.apps_reviewed or state.get("creation"), "apps")
    state.setdefault("creation", "agentworks installation " + uuid.uuid4().hex)
    save(path, state)
    try:
        api(
            "user/repos",
            "POST",
            dict(
                name="agentworks-actions",
                private=True,
                auto_init=True,
                has_issues=True,
                description=state["creation"],
            ),
        )
    except RuntimeError:
        # Preserve the nonce even if the response or the subsequent read was lost.
        info = api(repo.root, optional=True)
        require(info and info.get("description") == state["creation"], "installation")
        raise
    return api(repo.root)


def install(repo: Repository, files: dict[str, bytes], path: Path, state: JsonObject) -> None:
    desired = release.manifest(files)
    state["pending"] = desired
    save(path, state)
    for key, content in files.items():
        current, sha = repo.read(key)
        if current == content:
            continue
        actual = release.manifest({key: current})[key] if current is not None else None
        require(actual == state["managed"].get(key), "conflict")
        try:
            repo.put(key, content, sha)
        except RuntimeError:
            if repo.read(key)[0] != content:
                raise
        require(repo.read(key)[0] == content, "installation")
    state.update(managed=state.pop("pending"), release=release.pin(files))
    save(path, state)


def audit(
    repo: Repository, authorize: Callable[[], tuple[Repository, JsonObject]], info: JsonObject
) -> str:
    try:
        _, current = authorize()
    except (RuntimeError, ValueError):
        raise Blocked("access") from None
    require(
        current == info
        and info["permissions"]["admin"] is True
        and info["permissions"]["push"] is True,
        "access",
    )
    settings, defaults = permissions(repo)
    access = dict(permissions=info["permissions"], settings=settings, defaults=defaults)
    return sha256(json.dumps(access, sort_keys=True).encode()).hexdigest()


def permissions(repo: Repository, *, audit: bool = False) -> tuple[JsonObject, JsonObject]:
    if audit:
        require(
            not api(repo.root + "/invitations", pages=True, audit=True)
            and all(
                key["read_only"] is True for key in api(repo.root + "/keys", pages=True, audit=True)
            ),
            "access",
        )
    settings = api(repo.root + "/actions/permissions", audit=audit)
    defaults = api(repo.root + "/actions/permissions/workflow", audit=audit)
    require(
        settings["enabled"] is True
        and settings["allowed_actions"] == "all"
        and defaults["default_workflow_permissions"] == "read"
        and defaults["can_approve_pull_request_reviews"] is False,
        "access",
    )
    return settings, defaults


def check_dispatch(repo: Repository) -> None:
    workflow = api(repo.root + "/actions/workflows/agentworks.yml")
    require(workflow["state"] == "active" and workflow["path"] == release.WORKFLOW, "access")


def inventory(repo: Repository, desired: dict[str, str]) -> JsonObject:
    tree = api(repo.root + "/git/trees/" + repo.branch + "?recursive=1")
    require(not tree.get("truncated"), "conflict")
    blobs: dict[str, str] = {}
    for item in tree["tree"]:
        key = item["path"]
        if item["type"] == "tree":
            continue
        require(item["mode"] == "100644" and item["type"] == "blob", "conflict")
        if key in desired:
            blobs[key] = item["sha"]
        else:
            require(
                not key.startswith((".github/", "agentworks/"))
                and not key.endswith((".py", ".pyc", ".pth", ".so", ".zip")),
                "conflict",
            )
    return blobs


def active(node: JsonObject) -> bool:
    if node.get("status") not in ("failed", "complete", "stopped"):
        return True
    return any(
        active(child) for key in ("issues", "children") for child in node.get(key, {}).values()
    )


def busy(repo: Repository) -> bool:
    return any(
        active(record) or any(watchers.targets(record))
        for _, record in watchers.runs(repo, include_validations=True)
    )


def changes(current: JsonObject, desired: JsonObject) -> JsonObject:
    return {
        key: dict(before=current.get(key), after=value)
        for key, value in desired.items()
        if current.get(key) != value
    }


def validate_config(config: Config) -> None:
    # Never copy arbitrary CLI responses or provider material into the installed release.
    names = (
        "owner",
        "branch",
        "gateway",
        "gateway_id",
        "workspace",
        "denied_workspace",
        "workspace_id",
        "denied_workspace_id",
        "policy",
        "cli_version",
        "installation",
    )
    openshell.validate_account(config)
    providers.validate(config["providers"])
    worker.validate_jira(config)
    require(
        config["policy"] == sandbox.digest(sandbox.BASE)
        and config["cli_version"] == openshell.VERSION
        and config["workspace_mode"] in ("existing", "managed")
        and type(config["workspace_version"]) is int
        and config["workspace_version"] > 0
        and set(config)
        == set(names)
        | {
            "jira_site",
            "jira_email",
            "workspace_mode",
            "workspace_version",
            "providers",
            "principal",
            "endpoint",
            "issuer",
            "audience",
            "client_id",
            "owner_id",
            "repository_id",
            "image",
            "target",
            "codex",
            "inputs",
            "tools",
            "project",
            "sandbox",
        }
        and all(re.fullmatch(r"[a-zA-Z0-9._/-]{1,128}", config[key]) for key in names)
        and re.fullmatch(r"[a-zA-Z0-9._-]+/[a-zA-Z0-9._-]+", config["target"])
        and config["sandbox"] == "both"
        and (config["project"] is None or jira_project(config["project"]))
        and set(config["tools"]) == {"git", "gh", "python", "node", "jira"}
        and all(
            re.fullmatch("[0-9]+(?:[.][0-9]+){1,3}", value) for value in config["tools"].values()
        )
        and set(config["inputs"]) == {"Dockerfile", "jira.lock", "base"}
        and all(re.fullmatch("[0-9a-f]{64}", value) for value in config["inputs"].values())
        and re.fullmatch(r"[a-zA-Z0-9._:/-]+@sha256:[a-f0-9]{64}", config["image"])
        and re.fullmatch(r"[a-zA-Z0-9._+ -]{1,128}", config["codex"])
        and type(config["owner_id"]) is int
        and type(config["repository_id"]) is int,
        "installation",
    )


def prepare(
    args: Namespace, authorize: Callable[[], tuple[Repository, JsonObject]], result: JsonObject
) -> tuple[Repository, JsonObject, Config, str, Path, JsonObject] | None:
    repo, info = preflight(args, result)
    owner_id = result["observed"]["owner_id"]
    path = Path.home() / ".config/agentworks" / f"installation-{owner_id}.json"
    state: JsonObject = (
        json.loads(path.read_bytes(), object_pairs_hook=openshell.unique) if path.exists() else {}
    )
    installed = state.get("config")
    adopting = info and not state
    if adopting:
        # Only a complete, recognizable installation may be considered for review.
        raw = repo.read("factory.json")[0]
        if not raw:
            raise Blocked("conflict")
        installed = json.loads(raw, object_pairs_hook=openshell.unique)
    if installed:
        validate_config(installed)
        require(
            installed["owner_id"] == owner_id and installed["owner"] == repo.owner, "installation"
        )
    config: JsonObject = dict(state.get("pending_config") or installed or {})
    require(
        all(config.get(key, value) == value for key, value in args.account.items()), "workspace"
    )
    config.update(args.account)
    config.setdefault("installation", uuid.uuid4().hex)
    config.setdefault("target", os.getenv("AGENTWORKS_TARGET", ""))
    config["target"] = args.target or config["target"]
    require(
        re.fullmatch(r"[a-zA-Z0-9._-]+/[a-zA-Z0-9._-]+", config["target"])
        and (args.jira_project is None or jira_project(args.jira_project)),
        "arguments",
    )
    require(not args.openshell_only, "isolation")
    config.update(project=args.jira_project or config.get("project"), sandbox="both")
    for key in ("jira_site", "jira_email"):
        config[key] = os.getenv("AGENTWORKS_" + key.upper(), config.get(key, ""))
    worker.validate_jira(config)
    result.update(expected=dict(worker=config["principal"], workspace=args.workspace))
    result["observed"]["worker"] = config["principal"]
    present, granted = provision.inspect(args, config, args.admin_env, result)
    if present:
        preview = copy(args)
        preview.plan = True
        if installed:
            state.setdefault("providers", installed["providers"])
        providers.ensure(preview, config, args.admin_env, state, lambda: None, result)
    else:
        providers.preflight(args)
        result["steps"]["providers"] = "pending"
    endpoints = providers.approved_profiles()["jira"]["endpoints"]
    require(
        endpoints
        and all(
            endpoint.get("host") == config["jira_site"].removeprefix("https://")
            and endpoint.get("port") == 443
            for endpoint in endpoints
        ),
        "registration",
    )
    if config["workspace_mode"] == "existing" and not installed and "pending_config" not in state:
        scope = dict(
            args.account,
            owner=owner_id,
            workspace_id=config["workspace_id"],
            version=config["workspace_version"],
            control_id=config["denied_workspace_id"],
            profiles=os.environ["AGENTWORKS_PROVIDER_SHA256"],
            target=config["target"],
        )
        token = sha256(json.dumps(scope, sort_keys=True).encode()).hexdigest()
        if args.plan or args.adopt != token:
            result.update(
                approval=token,
                first_incomplete="workspace-adoption",
                resources=dict(workspace=args.workspace, workspace_id=config["workspace_id"]),
            )
            require(args.plan, "adoption")
            result.update(
                state="planned",
                reason="workspace",
                action="decision",
                responsible="developer",
                next_action="agentworks setup --json --apps-reviewed --adopt " + token,
            )
            return
    args.registry = args.registry or os.getenv("AGENTWORKS_REGISTRY")
    current_image, build = image.plan(
        args,
        cast(image.Plan, result),
        cast(image.State, state),
        installed,
        {"id": config["gateway_id"]},
    )
    if not info:
        require(not state.get("repository_id"), "installation")
        if args.plan:
            result["steps"].update(repository="create", installation="pending", probe="pending")
            result.update(
                state="planned",
                responsible="developer",
                reason="absent",
                first_incomplete="repository",
                action="decision",
                next_action=REMEDIES["apps"],
            )
            return
        info = create(repo, path, state, args)
    access = audit(repo, authorize, info)
    repo.branch = info["default_branch"]
    for previous in (state, config):
        require(
            type(info["id"]) is int
            and info["owner"]["id"] == owner_id
            and info["id"] == previous.get("repository_id", info["id"])
            and repo.branch == previous.get("branch", repo.branch),
            "installation",
        )
    config.update(owner=repo.owner, owner_id=owner_id, repository_id=info["id"], branch=repo.branch)
    if not installed:
        config.update(
            policy=sandbox.digest(sandbox.BASE),
            cli_version=openshell.VERSION,
            codex="codex-cli 0.175.0",
            tools=dict(git="2.47.3", gh="2.100.0", python="3.12.16", node="24.21.0", jira="0.3.0"),
        )
    config.update(image=current_image, inputs=build)
    files = release.bundle(config)
    desired = release.manifest(files)
    current = inventory(repo, desired)
    if release.WORKFLOW in current:
        check_dispatch(repo)
    if "creation" in state:
        require(info.get("description") == state["creation"], "installation")
        state.setdefault("managed", {})
    if adopting:
        require(current.keys() == desired.keys(), "conflict")
        state["managed"] = current
    baseline = state["managed"]
    if "pending" in state:
        require(
            state["pending"] == desired
            and baseline.keys() <= current.keys()
            and current.items() <= (baseline.items() | desired.items()),
            "conflict",
        )
    else:
        require(current == baseline, "conflict")
    require(
        state.get("access") == access
        or args.apps_reviewed
        or (state.get("creation") and not state.get("access")),
        "apps",
    )
    result["steps"].update(
        repository="verified", apps="reviewed", issues="enabled" if info["has_issues"] else "enable"
    )
    if adopting:
        binding = dict(
            owner=owner_id,
            repository=info["id"],
            branch=repo.branch,
            access=access,
            baseline=baseline,
            release=release.pin(files),
            issues=info["has_issues"],
        )
        token = sha256(json.dumps(binding, sort_keys=True).encode()).hexdigest()
        if args.plan or args.adopt != token:
            result.update(
                approval=token, first_incomplete="adoption", changes=changes(current, desired)
            )
            require(args.plan, "adoption")
            result.update(
                state="planned",
                reason="unmanaged",
                action="decision",
                responsible="developer",
                next_action="agentworks setup --json --apps-reviewed --adopt " + token,
            )
            return
    if (current != desired or not granted) and busy(repo):
        raise Blocked("active")
    if not info["has_issues"]:
        if args.plan:
            result.update(
                state="planned",
                first_incomplete="issues",
                action="command",
                reason="disabled",
                responsible="developer",
                next_action="agentworks setup --json",
            )
            return
        with suppress(RuntimeError):
            api(repo.root, "PATCH", {"has_issues": True})
        require(api(repo.root)["has_issues"] is True, "access")
    state.update(access=access, repository_id=info["id"], owner_id=owner_id, branch=repo.branch)
    if args.plan:
        if current != desired or "pending" in state or not granted:
            result.update(
                state="planned",
                changes=changes(current, desired),
                first_incomplete="installation"
                if granted
                else "membership"
                if present
                else "workspace",
                action="command",
                reason="partial",
                responsible="developer",
                next_action="agentworks setup --json",
            )
            return
        return repo, info, cast("Config", config), release.pin(files), path, state

    state["pending_config"] = config
    save(path, state)
    provision.ensure(args, config, args.admin_env, state, lambda: save(path, state), result)
    config.update(image=image.ensure(cast(image.State, state), config["gateway_id"], build))
    validate_config(cast("Config", config))
    files = release.bundle(config)
    pin = release.pin(files)
    if current != release.manifest(files) or "pending" in state:
        install(repo, files, path, state)
    require(inventory(repo, state["managed"]) == state["managed"], "conflict")
    state.update(config=state.pop("pending_config"), release=pin)
    state.pop("creation", None)
    state.setdefault("releases", {})[pin] = state["managed"]
    save(path, state)
    return repo, info, cast("Config", config), pin, path, state
