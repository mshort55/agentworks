"""Launch only owned, digest-pinned workers with explicit provider attachments."""

from __future__ import annotations

import json
import secrets
import subprocess
import tempfile
from contextlib import suppress
from hashlib import sha256
from pathlib import Path
from typing import TYPE_CHECKING

from . import openshell, providers, provision
from .contracts import is_object
from .hosted import Blocked, require

if TYPE_CHECKING:
    from .contracts import JsonObject
    from .gateway import Workspace


# Deny network access except the rules composed by the pinned profiles.
BASE = dict(
    version=1,
    filesystem_policy=dict(
        include_workdir=True,
        read_only=["/usr", "/bin", "/lib", "/lib64", "/etc", "/opt", "/proc", "/dev/urandom"],
        read_write=["/sandbox", "/tmp", "/dev/null"],
    ),
    landlock=dict(compatibility="hard_requirement"),
    process=dict(run_as_user="sandbox", run_as_group="sandbox"),
)


def attachments(role: str) -> list[str]:
    if role in ("read-only", "coding"):
        return ["github-read", "jira-read", "openai"]
    if role == "jira":
        return ["jira-write", "openai"]
    require(role in ("publisher", "reply", "promotion", "notice", "close", "rerun"), "worker")
    return ["github-write", "openai"]


def digest(value: object) -> str:
    return sha256(json.dumps(value, sort_keys=True, allow_nan=False).encode()).hexdigest()


def policy(workspace: Workspace, names: list[str], base: JsonObject) -> JsonObject:
    """Bind composed routes to workspace profile and provider pins, not names alone."""
    config = workspace.config
    pinned = config["providers"]
    providers.validate(pinned)
    cmd = workspace.command[:-1]
    versions: dict[str, int] = {}
    rules = dict(base.get("network_policies", {}))
    profiles = json.loads(
        openshell.run(*cmd, "profile", "list", "--type", "provider", "-o", "json"),
        object_pairs_hook=openshell.unique,
    )
    for profile in profiles:
        selected = [name for name in names if pinned[name]["profile"] == profile["id"]]
        for name in selected:
            require(
                name not in versions
                and profile.pop("scope") == "workspace"
                and profile.pop("source") == "user",
                "providers",
            )
            version = profile.pop("resource_version")
            require(
                type(version) is int
                and version == pinned[name]["profile_version"]
                and digest(profile) == pinned[name]["digest"]
                and profile["endpoints"]
                and profile["binaries"],
                "providers",
            )
            versions[name] = version
            key = "_provider_" + name.replace("-", "_")
            rules[key] = dict(
                name=key,
                endpoints=profile["endpoints"],
                binaries=[dict(path=path) for path in profile["binaries"]],
            )
    require(versions.keys() == set(names), "providers")
    seen: set[str] = set()
    for item in provision.pages(cmd + ["provider", "list"], None, "providers", "providers"):
        name = item["name"]
        if name in names:
            pin = pinned[name]
            require(
                name not in seen
                and item["id"] == pin["id"]
                and item["workspace"] == config["workspace"]
                and item["labels"] == {"agentworks": config["installation"]}
                and item["type"] == pin["profile"]
                and type(item["resource_version"]) is int
                and item["resource_version"] == pin["version"],
                "providers",
            )
            seen.add(name)
    require(seen == set(names), "providers")
    return dict(BASE, network_policies=rules)


def get(workspace: Workspace, name: str) -> JsonObject | None:
    proc = subprocess.run(
        workspace.command + ["get", name, "-o", "json"],
        timeout=30,
        capture_output=True,
        text=True,
        stdin=subprocess.DEVNULL,
    )
    if proc.returncode == 1 and not proc.stdout.strip():
        # CLI error prose varies. Require complete, scoped absence evidence.
        rows = list(provision.pages(workspace.command + ["list"], None, "sandboxes", "worker"))
        require(
            all(
                row["workspace"] == workspace.config["workspace"] and row["name"] != name
                for row in rows
            ),
            "worker",
        )
        return None
    require(proc.returncode == 0, "worker")
    value = json.loads(proc.stdout, object_pairs_hook=openshell.unique)
    require(is_object(value), "worker")
    return value


def creation_policy(workspace: Workspace, role: str, permission: JsonObject | None) -> JsonObject:
    if role != "publisher":
        return BASE
    from .transfer import route

    if not permission:
        raise Blocked("worker")
    require(permission["kind"] == role, "worker")
    return dict(BASE, network_policies=route(workspace.config, permission))


def launch(
    workspace: Workspace, name: str, role: str, permission: JsonObject | None = None
) -> JsonObject:
    from . import ownership

    names = attachments(role)
    base = creation_policy(workspace, role, permission)
    expected = policy(workspace, names, base)
    config = workspace.config
    # No retries on an ambiguous create. A matching persisted marker allows
    # recovery via get. A prior owner or a replacement must survive untouched.
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "policy.yaml"
        path.write_text(json.dumps(base))
        openshell.run(*workspace.command[:-1], "policy", "lint", path)
        require(get(workspace, name) is None, "worker")
        claim = ownership.start(workspace, name)
        require(claim["role"] == role, "worker")
        cmd = workspace.command + [
            "create",
            "--detach",
            "--no-auto-providers",
            "--no-create-retry",
            "--no-tty",
            "--name",
            name,
            "--from",
            config["image"],
            "--policy",
            str(path),
            "--annotation",
            "agentworks=" + claim["marker"],
            "--label",
            "role=" + role,
            "--annotation",
            "image=" + config["image"],
            "-o",
            "json",
        ]
        for provider in names:
            cmd.extend(["--provider", provider])
        try:
            try:
                created = subprocess.run(
                    cmd, capture_output=True, timeout=330, stdin=subprocess.DEVNULL
                )
            except subprocess.TimeoutExpired:
                created = None
            if created and not created.returncode:
                ownership.verify(
                    workspace, name, json.loads(created.stdout, object_pairs_hook=openshell.unique)
                )
            claim = inspect(workspace, name, role, expected, permission)
            transport(workspace, name, role)
            return claim
        except Exception:
            # Only this successful transition to attempted may trigger startup cleanup.
            remove(workspace, name)
            raise


# Send the challenge on stdin. The probe never prints credential material.
CHALLENGE = r"""
import hashlib, os, re, sys
if any(key in os.environ for key in ("OPENSHELL_OIDC_CLIENT_SECRET", "AGENTWORKS_WORKER_CLIENT_SECRET",
                                     "JIRA_ACCESS_TOKEN", "GITHUB_TOKEN")):
    raise SystemExit(1)
for key in ("GH_TOKEN", "JIRA_API_TOKEN", "OPENAI_API_KEY"):
    if key in sys.argv[1:]:
        if not re.fullmatch("openshell:resolve:env:(?:v[0-9]+_)?" + key, os.getenv(key, "")):
            raise SystemExit(1)
    elif key in os.environ:
        raise SystemExit(1)
print(hashlib.sha256(sys.stdin.buffer.read()).hexdigest())
raise SystemExit(43)
"""


def transport(workspace: Workspace, name: str, role: str) -> None:
    from .gateway import inside

    run = inside(workspace, name)
    cwd = subprocess.run(
        run + ["pwd", "-P"], timeout=30, capture_output=True, stdin=subprocess.DEVNULL
    )
    require(cwd.returncode == 0 and cwd.stdout == b"/sandbox\n", "worker")
    keys = [providers.KEYS[provider.split("-")[0]] for provider in attachments(role)]
    nonce = secrets.token_bytes(32)
    probe = subprocess.run(
        run + ["python3", "-I", "-c", CHALLENGE, *keys],
        input=nonce,
        timeout=30,
        capture_output=True,
    )
    require(
        probe.returncode == 43 and probe.stdout == sha256(nonce).hexdigest().encode() + b"\n",
        "worker",
    )


def inspect(
    workspace: Workspace,
    name: str,
    role: str,
    expected: JsonObject | None = None,
    permission: JsonObject | None = None,
) -> JsonObject:
    from . import ownership

    names = attachments(role)
    base = creation_policy(workspace, role, permission)
    expected = expected or policy(workspace, names, base)
    actual = get(workspace, name)
    if actual is None:
        raise Blocked("worker")
    if role == "coding" and actual["phase"] == "Stopped":
        from .transfer import resume

        resume(workspace, name)
        actual = get(workspace, name)
        if actual is None:
            raise Blocked("worker")
    claim = ownership.verify(workspace, name, actual)
    admission = actual["configuration_admission"]
    require(
        claim["role"] == role
        and actual["labels"]["role"] == role
        and actual["annotations"]["image"] == workspace.config["image"]
        and actual["phase"] == "Ready"
        and admission["state"] == "accepted"
        and actual["policy_source"] == "sandbox"
        and digest(actual["policy"]) == digest(expected),
        "worker",
    )
    attached = list(
        provision.pages(workspace.command + ["provider", "list", name], None, "providers", "worker")
    )
    require(sorted(row["name"] for row in attached) == sorted(names), "worker")
    for row in attached:
        service = row["name"].split("-")[0]
        require(
            row["type"] == "aw-" + service
            and not row["config_keys"]
            and row["credential_keys"] == [providers.KEYS[service]],
            "worker",
        )
    for mode, payload in (("--base", base), ("--full", expected)):
        raw = openshell.run(*workspace.command[:-1], "policy", "get", name, mode, "-o", "json")
        value = json.loads(raw, object_pairs_hook=openshell.unique)
        versions = (
            value["version"],
            value["active_version"],
            actual["revision"],
            admission["policy_version"],
        )
        revisions = (admission["config_revision"], value["config_revision"])
        require(
            all(type(n) is int and n > 0 for n in versions + revisions)
            and len(set(versions)) == len(set(revisions)) == 1
            and value["sandbox"] == name
            and value["scope"] == value["policy_source"] == "sandbox"
            and value["status"] == "effective"
            and value["hash"]
            and value["hash"] == admission["policy_hash"]
            and digest(value["policy"]) == digest(payload),
            "worker",
        )
    return claim


def exists(workspace: Workspace, name: str) -> bool:
    from . import ownership

    actual = get(workspace, name)
    if actual is None:
        return False
    ownership.verify(workspace, name, actual)
    return True


def remove(workspace: Workspace, name: str) -> None:
    if exists(workspace, name):
        with suppress(subprocess.SubprocessError):
            openshell.run(*workspace.command, "delete", name)
        require(get(workspace, name) is None, "cleanup")
