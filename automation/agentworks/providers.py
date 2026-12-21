"""Manage workspace-scoped OpenShell profiles and provider instances."""

from __future__ import annotations

import json
import os
import re
import subprocess
import tempfile
from contextlib import suppress
from hashlib import sha256
from pathlib import Path
from typing import TYPE_CHECKING

from . import openshell
from .contracts import is_object
from .hosted import Blocked, require

if TYPE_CHECKING:
    from argparse import Namespace
    from collections.abc import Callable

    from .contracts import JsonObject


KEYS = {"github": "GH_TOKEN", "jira": "JIRA_API_TOKEN", "openai": "OPENAI_API_KEY"}
INSTANCES = ("github-read", "github-write", "jira-read", "jira-write", "openai")


def secrets() -> dict[str, str]:
    return {
        name: os.environ.pop("AGENTWORKS_" + name.upper().replace("-", "_") + "_TOKEN", "")
        for name in INSTANCES
    }


def credentials(args: Namespace, actual: JsonObject) -> None:
    values = [v for v in args.provider_secrets.values() if v]
    require(
        all(v == v.strip() and v not in (args.admin_secret, args.worker_secret) for v in values)
        and len(set(values)) == len(values)
        and all(args.provider_secrets[n] for n in INSTANCES if n not in actual),
        "providers",
    )


def preflight(args: Namespace) -> None:
    credentials(args, {})
    try:
        approved_profiles()
    except (Blocked, OSError, ValueError, KeyError, TypeError, AttributeError):
        raise Blocked("providers") from None


def approved_profiles() -> JsonObject:
    path = Path(os.environ["AGENTWORKS_PROVIDER_PROFILES"])
    require(path.is_absolute() and path.is_file() and not path.is_symlink(), "providers")
    raw = path.read_bytes()
    require(sha256(raw).hexdigest() == os.getenv("AGENTWORKS_PROVIDER_SHA256"), "providers")
    profiles = json.loads(raw, object_pairs_hook=openshell.unique)
    require(profiles.keys() == KEYS.keys(), "providers")
    for service, profile in profiles.items():
        (credential,) = profile["credentials"]
        require(
            profile["id"] == "aw-" + service
            and set(profile)
            <= {
                "id",
                "display_name",
                "description",
                "category",
                "credentials",
                "binaries",
                "endpoints",
                "inference_capable",
            }
            and credential["env_vars"] == [KEYS[service]]
            and credential["required"] is True
            and credential.get("query_param", "") == ""
            and set(credential)
            <= {
                "name",
                "required",
                "description",
                "env_vars",
                "auth_style",
                "header_name",
                "query_param",
            },
            "providers",
        )
    return profiles


def ensure(
    args: Namespace,
    config: JsonObject,
    admin_env: dict[str, str],
    state: JsonObject,
    save: Callable[[], None],
    result: JsonObject,
) -> JsonObject:
    try:
        return reconcile(args, config, admin_env, state, save, result)
    except (
        Blocked,
        OSError,
        ValueError,
        KeyError,
        TypeError,
        AttributeError,
        subprocess.SubprocessError,
    ):
        raise Blocked("providers") from None


def reconcile(
    args: Namespace,
    config: JsonObject,
    admin_env: dict[str, str],
    state: JsonObject,
    save: Callable[[], None],
    result: JsonObject,
) -> JsonObject:
    command = [args.openshell, "--gateway", args.gateway, "--workspace", args.workspace]
    owner = config["installation"]

    profiles = approved_profiles()
    with tempfile.TemporaryDirectory() as directory:
        for service, profile in profiles.items():
            path = Path(directory) / (service + ".json")
            profile["annotations"] = {"agentworks": owner}
            path.write_text(json.dumps(profile))
            openshell.run(*command, "profile", "lint", "-f", path, env=admin_env)
        return apply(args, command, admin_env, owner, directory, profiles, state, save, result)


def validate(proof: JsonObject, *, partial: bool = False) -> bool:
    require(
        is_object(proof)
        and set(proof) <= set(INSTANCES)
        and (partial or len(proof) == len(INSTANCES)),
        "providers",
    )
    profiles: JsonObject = {}
    ids: set[str] = set()
    for name, item in proof.items():
        profile = "aw-" + name.split("-")[0]
        require(
            is_object(item)
            and set(item) == {"id", "version", "profile", "profile_version", "digest"}
            and item["profile"] == profile
            and isinstance(item["id"], str)
            and re.fullmatch(r"[A-Za-z0-9_.-]{1,128}", item["id"])
            and item["id"] not in ids
            and isinstance(item["digest"], str)
            and re.fullmatch("[a-f0-9]{64}", item["digest"])
            and all(type(v) is int and v > 0 for v in (item["version"], item["profile_version"])),
            "providers",
        )
        ids.add(item["id"])
        pin = (item["digest"], item["profile_version"])
        require(profiles.setdefault(profile, pin) == pin, "providers")
    return True


def apply(
    args: Namespace,
    command: list[str],
    admin_env: dict[str, str],
    owner: str,
    directory: str,
    profiles: JsonObject,
    state: JsonObject,
    save: Callable[[], None],
    result: JsonObject,
) -> JsonObject:
    from .provision import pages

    def inventory() -> JsonObject:
        raw = openshell.run(
            *command, "profile", "list", "--type", "provider", "-o", "json", env=admin_env
        )
        catalog = json.loads(raw, object_pairs_hook=openshell.unique)
        require(isinstance(catalog, list), "providers")
        pins: JsonObject = {}
        for row in catalog:
            name = row["id"]
            if row.get("scope") == "platform" or row.get("source") == "builtin":
                require(name not in digests, "providers")
                continue
            version = row.pop("resource_version")
            require(
                row.pop("scope") == "workspace"
                and row.pop("source") == "user"
                and name not in pins
                and type(version) is int
                and version > 0
                and digest(row) == digests[name],
                "providers",
            )
            pins[name] = version
        return pins

    def instances() -> JsonObject:
        proof: JsonObject = {}
        for row in pages(command + ["provider", "list"], admin_env, "providers", "providers"):
            name = row["name"]
            service = name.split("-")[0]
            profile = "aw-" + service
            require(
                name in INSTANCES
                and name not in proof
                and row["type"] == profile
                and row["labels"] == {"agentworks": owner}
                and row["workspace"] == args.workspace
                and row["credential_keys"] == [KEYS[service]]
                and not row.get("config_keys"),
                "providers",
            )
            proof[name] = dict(
                id=row["id"],
                version=row["resource_version"],
                profile=profile,
                profile_version=versions[profile],
                digest=digests[profile],
            )
        validate(proof, partial=True)
        return proof

    def digest(profile: JsonObject) -> str:
        return sha256(json.dumps(profile, sort_keys=True, allow_nan=False).encode()).hexdigest()

    digests = {p["id"]: digest(p) for p in profiles.values()}
    saved = state.get("providers", {})
    versions = inventory()
    actual = instances()
    if saved:
        validate(saved)
        require(actual == saved, "providers")
        result["steps"]["providers"] = "verified"
        return saved

    # A matching name or label alone never authorizes adoption. Record one
    # intended operation before issue, including the approved profile digests.
    progress = state.get("provider_progress", dict(profiles={}, instances={}, digests=digests))
    require(progress["digests"] == digests, "providers")
    for key, current in (("profiles", versions), ("instances", actual)):
        prior = progress[key]
        require(
            prior.items() <= current.items()
            and current.keys() - prior.keys() <= {progress.get("pending")},
            "providers",
        )
    credentials(args, actual)
    result["steps"]["providers"] = "create"
    if args.plan:
        return actual

    def write(name: str, *cmd: str | Path, env: dict[str, str] = admin_env) -> None:
        state["provider_progress"] = dict(
            profiles=versions, instances=actual, digests=digests, pending=name
        )
        save()
        # Resolve from a fresh listing even if the acknowledgement was lost.
        with suppress(OSError, ValueError, subprocess.SubprocessError):
            openshell.run(*command, *cmd, env=env)

    for service, profile in profiles.items():
        name = profile["id"]
        if name not in versions:
            write(name, "profile", "import", "-f", Path(directory) / (service + ".json"))
            updated = inventory()
            require(updated == versions | {name: updated[name]}, "providers")
            versions = updated
    for name in INSTANCES:
        if name not in actual:
            service = name.split("-")[0]
            key = KEYS[service]
            write(
                name,
                "provider",
                "create",
                "--name",
                name,
                "--type",
                profiles[service]["id"],
                "--label",
                "agentworks=" + owner,
                "--credential",
                key,
                env=admin_env | {key: args.provider_secrets[name]},
            )
            updated = instances()
            require(
                updated == actual | {name: updated[name]} and inventory() == versions, "providers"
            )
            actual = updated
    validate(actual)
    state["providers"] = actual
    state.pop("provider_progress", None)
    save()
    result["steps"]["providers"] = "verified"
    return actual
