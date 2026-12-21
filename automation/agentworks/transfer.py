"""Coordinate a one-use OpenShell service. Only the sandboxes handle Git data."""

from __future__ import annotations

import json
import re
import secrets
import select
import subprocess
from contextlib import contextmanager
from hashlib import sha256
from pathlib import Path
from typing import TYPE_CHECKING

from . import gateway, git_transfer, hosted, openshell, ownership, sandbox, targets
from .github import Repository

if TYPE_CHECKING:
    from collections.abc import Generator, Mapping

    from .contracts import Config, JsonObject
    from .gateway import Workspace


def require(condition: object) -> None:
    if not condition:
        raise ValueError(
            "Unverified private transfer. Inspect retained work and service access before Retry."
        )


def host(config: Mapping[str, object], source: str) -> str:
    ownership.path(source)
    proof = targets.transfer(config)
    require(all(proof.get(k) is True for k in ("private_https", "secret_stdin", "safe_restart")))
    return f"{config['workspace']}--{source}--git.{proof['domain']}"


def route(config: Config, permission: JsonObject) -> JsonObject:
    endpoint = dict(
        host=host(config, permission["source"]),
        port=443,
        protocol="rest",
        enforcement="enforce",
        rules=[dict(allow=dict(method="GET", path="/pack"))],
    )
    target = permission["push_target"]
    require(
        re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", target)
        and not set(target.split("/")) & {".", ".."}
    )
    rules = [
        dict(allow=dict(method=method, path=f"/{target}.git/{path}"))
        for method, path in (
            ("GET", "info/refs"),
            ("POST", "git-receive-pack"),
            ("POST", "git-upload-pack"),
        )
    ]
    remote = dict(host="github.com", port=443, protocol="rest", enforcement="enforce", rules=rules)
    return dict(
        transfer=dict(
            name="transfer", endpoints=[endpoint], binaries=[dict(path="/usr/bin/python3.12")]
        ),
        publish=dict(
            name="publish",
            endpoints=[remote],
            binaries=[dict(path="/usr/lib/git-core/git-remote-http")],
        ),
    )


def phase(workspace: Workspace, name: str) -> str:
    actual = sandbox.get(workspace, name)
    if actual is None:
        raise ValueError("Missing transfer sandbox")
    claim = ownership.verify(workspace, name, actual)
    require(
        claim["role"] == actual["labels"]["role"] == "coding"
        and actual["annotations"]["image"] == workspace.config["image"]
    )
    return actual["phase"]


def stop(workspace: Workspace, name: str) -> None:
    try:
        if phase(workspace, name) != "Stopped":
            openshell.run(*workspace.command, "stop", name)
            require(phase(workspace, name) == "Stopped")
    except (OSError, subprocess.SubprocessError, KeyError, TypeError, hosted.Blocked):
        raise ValueError(
            "Cannot verify coding sandbox termination. Inspect retained work before Retry."
        ) from None


def services(workspace: Workspace, name: str) -> list[JsonObject]:
    raw = openshell.run(*workspace.command[:-1], "service", "list", name, "-o", "json")
    value = json.loads(raw, object_pairs_hook=openshell.unique)
    require(
        value.keys() == {"services", "next_page_token"}
        and value["next_page_token"] == ""
        and isinstance(value["services"], list)
    )
    return value["services"]


def record(workspace: Workspace, name: str, old: JsonObject | None, new: JsonObject | None) -> None:
    repo = Repository(workspace.config["owner"])
    saved, sha = ownership.read(repo, workspace.config, name)
    require(saved.get("transfer") == old)
    saved["transfer"] = new
    repo.put(ownership.path(name), json.dumps(saved).encode(), sha)


def cleanup(workspace: Workspace, name: str) -> None:
    """A stopped sandbox retains service definitions. Reconcile only our saved endpoint."""
    pending = ownership.lookup(workspace, name).get("transfer")
    entries = services(workspace, name)
    if entries:
        require(pending and entries == [pending])
        phase(workspace, name)
        openshell.run(*workspace.command[:-1], "service", "delete", name, "git")
        require(not services(workspace, name))
    if pending:
        record(workspace, name, pending, None)


def resume(workspace: Workspace, name: str) -> None:
    host(workspace.config, name)
    cleanup(workspace, name)
    require(phase(workspace, name) == "Stopped")
    openshell.run(*workspace.command, "start", name)
    require(phase(workspace, name) == "Ready")


def worker(workspace: Workspace, name: str, operation: str) -> list[str]:
    program = Path(git_transfer.__file__).read_text()
    return gateway.inside(workspace, name) + ["/usr/bin/python3", "-I", "-c", program, operation]


def request(permission: JsonObject) -> JsonObject:
    return {
        key: permission[key]
        for key in (
            "branch",
            "push_target",
            "push_remote",
            "start",
            "expected",
            "tested",
            "signing_required",
            "signer",
        )
    }


@contextmanager
def exporter(
    workspace: Workspace, name: str, permission: JsonObject, token: str
) -> Generator[JsonObject]:
    command = worker(workspace, name, "export")
    with subprocess.Popen(
        command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL
    ) as proc:
        try:
            req = dict(request(permission), verifier=sha256(token.encode()).hexdigest())
            if proc.stdin is None or proc.stdout is None:
                raise ValueError("Missing transfer pipes")
            proc.stdin.write(json.dumps(req).encode())
            proc.stdin.close()
            require(select.select([proc.stdout], [], [], 120)[0])
            value = json.loads(proc.stdout.readline(256), object_pairs_hook=openshell.unique)
            require(
                value.keys() == {"port", "size", "digest"}
                and type(value["port"]) is int
                and 1024 <= value["port"] <= 65535
                and type(value["size"]) is int
                and 0 < value["size"] <= git_transfer.LIMIT
                and re.fullmatch("[0-9a-f]{64}", value["digest"])
            )
            yield value
            require(proc.wait(timeout=30) == 0)
        finally:
            if proc.poll() is None:
                proc.kill()


def handoff(workspace: Workspace, permission: JsonObject, publisher_name: str) -> None:
    name = permission["source"]
    try:
        dest = ownership.lookup(workspace, publisher_name)
        source = ownership.lookup(workspace, name)
        require(
            dest["role"] == "publisher"
            and source["role"] == "coding"
            and dest["id"]
            and source["id"]
            and dest["id"] != source["id"]
        )
        stop(workspace, name)
        origin = host(workspace.config, name)
        token = secrets.token_hex(32)
        try:
            resume(workspace, name)
            sandbox.inspect(workspace, name, "coding")
            require(not services(workspace, name))
            with exporter(workspace, name, permission, token) as data:
                url = "https://" + origin + "/"
                endpoint = dict(
                    service="git",
                    workspace=workspace.config["workspace"],
                    sandbox=name,
                    authorization_mode="bearer_passthrough",
                    url=url,
                    application_url=url,
                    gateway_url="",
                    target_port=data["port"],
                )
                record(workspace, name, None, endpoint)
                require(phase(workspace, name) == "Ready")
                openshell.run(
                    *workspace.command[:-1],
                    "service",
                    "expose",
                    name,
                    str(data["port"]),
                    "git",
                    "--authorization-mode",
                    "bearer-passthrough",
                )
                require(services(workspace, name) == [endpoint])
                payload = dict(
                    request(permission),
                    host=origin,
                    token=token,
                    size=data["size"],
                    digest=data["digest"],
                )
                result = subprocess.run(
                    worker(workspace, publisher_name, "receive"),
                    input=json.dumps(payload),
                    check=True,
                    timeout=120,
                    capture_output=True,
                    text=True,
                )
                require(result.stdout == permission["tested"] + "\n")
        finally:
            stop(workspace, name)
            cleanup(workspace, name)
    except (
        OSError,
        subprocess.SubprocessError,
        TypeError,
        AttributeError,
        KeyError,
        hosted.Blocked,
        ValueError,
    ):
        raise ValueError(
            "Cannot verify tested commit transfer or cleanup. Inspect retained work before Retry."
        ) from None


def push(workspace: Workspace, permission: JsonObject, publisher_name: str) -> str | None:
    """Read back the exact branch, including when Git lost a push acknowledgement."""
    try:
        require(phase(workspace, permission["source"]) == "Stopped")
        require(not services(workspace, permission["source"]))
        result = subprocess.run(
            worker(workspace, publisher_name, "push"),
            input=json.dumps(request(permission)),
            timeout=180,
            capture_output=True,
            text=True,
        )
        if result.returncode == 77:
            return None
        if result.returncode and "401 expired" in result.stderr:
            raise PermissionError("Access expired. Verify access before Retry.")
        if result.returncode:
            raise gateway.Interrupted
        require(re.fullmatch("[a-f0-9]{40}\n", result.stdout))
        return result.stdout.strip()
    except (subprocess.TimeoutExpired, FileNotFoundError):
        raise gateway.Interrupted from None
