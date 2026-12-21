"""Use a verified OpenShell CLI without replacing the developer's installation."""

from __future__ import annotations

from typing import TYPE_CHECKING

from .contracts import is_object, is_rows

if TYPE_CHECKING:
    from argparse import Namespace
    from collections.abc import Iterator

    from .contracts import JsonObject
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from contextlib import contextmanager
from hashlib import sha256
from pathlib import Path

from .hosted import Blocked, require

VERSION = "v0.1.12-rhaiv.3"
IMAGE = "quay.io/opendatahub/odh-openshell-cli"


def environment() -> dict[str, str]:
    return {
        name: os.environ[name]
        for name in ("PATH", "HOME", "XDG_CONFIG_HOME", "XDG_RUNTIME_DIR")
        if name in os.environ
    } | {"OPENSHELL_NO_BROWSER": "1", "PYTHONDONTWRITEBYTECODE": "1"}


def run(*command: str, env: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        command,
        env=env or environment(),
        check=True,
        timeout=120,
        text=True,
        capture_output=True,
        stdin=subprocess.DEVNULL,
    ).stdout.strip()


def engine() -> str:
    require(sys.platform == "linux", "cli-host")
    for name in ("podman", "docker"):
        if shutil.which(name):
            try:
                run(name, "info")
                return name
            except (OSError, subprocess.SubprocessError):
                continue
    raise Blocked("cli-engine")


def approved(path: Path, checksum: str) -> bool:
    return path.is_file() and sha256(path.read_bytes()).hexdigest() == checksum


def verify_version(path: Path) -> None:
    require(
        run(path, "--version") in ("openshell " + VERSION, "openshell " + VERSION[1:]), "cli-build"
    )


def install(tool: str, path: Path, digest: str, checksum: str) -> None:
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=path.parent) as stage:
        binary = Path(stage) / "openshell"
        container = run(tool, "create", IMAGE + "@" + digest, "true")
        require(re.fullmatch("[0-9a-f]{12,64}", container), "cli-build")
        try:
            run(tool, "cp", container + ":/usr/local/bin/openshell", binary)
        finally:
            run(tool, "rm", container)
        require(not binary.is_symlink() and approved(binary, checksum), "cli-build")
        binary.chmod(0o700)
        verify_version(binary)
        binary.replace(path)


def bootstrap(result: JsonObject, plan: bool) -> str | None:
    result["cli_version"] = VERSION
    steps = result.setdefault("steps", {})
    path = Path.home() / ".local/share/agentworks/bin/openshell"
    checksum = os.getenv("AGENTWORKS_CLI_SHA256", "")
    digest = os.getenv("AGENTWORKS_CLI_IMAGE_DIGEST", "")
    require(
        re.fullmatch("[a-f0-9]{64}", checksum) and re.fullmatch("sha256:[a-f0-9]{64}", digest),
        "cli-pin",
    )
    try:
        candidate = shutil.which("openshell")
        for binary in (path, Path(candidate) if candidate else None):
            if binary and approved(binary, checksum):
                verify_version(binary)
                steps["cli"] = "reuse"
                return str(binary)
        upgrade = path.exists() or candidate
        steps["cli"] = "upgrade" if upgrade else "install"
        tool = engine()
        if plan:
            result.update(
                state="planned",
                first_incomplete="cli",
                reason="pending",
                responsible="developer",
                action="command",
                next_action="agentworks setup --json",
            )
            return None
        install(tool, path, digest, checksum)
        steps["cli"] = "upgraded" if upgrade else "installed"
        return str(path)
    except (OSError, ValueError, subprocess.SubprocessError):
        raise Blocked("cli-build") from None


def unique(items: list[tuple[str, object]]) -> dict[str, object]:
    data = dict(items)
    require(len(items) == len(data), "gateway")
    return data


@contextmanager
def verified_administrator(args: Namespace, result: JsonObject) -> Iterator[dict[str, str]]:
    alias = args.gateway
    require(
        re.fullmatch("[A-Za-z0-9][A-Za-z0-9._-]{0,62}", alias)
        and re.fullmatch("[a-z0-9](?:[a-z0-9-]{0,17}[a-z0-9])?", args.workspace)
        and args.workspace != "default",
        "arguments",
    )
    endpoint = os.getenv("AGENTWORKS_GATEWAY_ENDPOINT")
    issuer = os.getenv("AGENTWORKS_GATEWAY_ISSUER")
    audience = os.getenv("AGENTWORKS_GATEWAY_AUDIENCE")
    subject = os.getenv("AGENTWORKS_ADMIN_SUBJECT")
    client = os.getenv("AGENTWORKS_ADMIN_CLIENT_ID")
    require(
        endpoint
        and issuer
        and audience
        and subject
        and client
        and secure_url(endpoint)
        and secure_url(issuer),
        "gateway-config",
    )
    try:
        rows = json.loads(
            run(args.openshell, "gateway", "list", "-o", "json"), object_pairs_hook=unique
        )
        require(
            is_rows(rows)
            and all(is_object(row) and isinstance(row.get("name"), str) for row in rows),
            "gateway",
        )
        matches = [r for r in rows if r["name"] == alias]
        require(
            len(matches) == 1
            and matches[0].get("endpoint") == endpoint
            and matches[0].get("auth") == "oidc",
            "gateway",
        )
        # gateway list omits the OIDC settings. Inspect only this registration's metadata.
        root = Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config"))
        path = root / "openshell/gateways" / alias / "metadata.json"
        require(
            root.is_absolute() and not path.is_symlink() and not path.parent.is_symlink(), "gateway"
        )
        metadata = json.loads(path.read_bytes(), object_pairs_hook=unique)
        require(
            is_object(metadata)
            and metadata.get("name") == alias
            and metadata.get("gateway_endpoint") == endpoint
            and metadata.get("auth_mode") == "oidc"
            and metadata.get("oidc_client_id") == client
            and metadata.get("oidc_issuer") == issuer
            and metadata.get("oidc_audience") == audience,
            "gateway",
        )
    except (OSError, ValueError, subprocess.SubprocessError):
        raise Blocked("gateway") from None
    command = [args.openshell, "--gateway", alias, "--workspace", args.workspace]
    reason = "gateway-identity"
    with administrator(args) as env:
        try:
            identity = json.loads(
                run(*command, "whoami", "-o", "json", env=env), object_pairs_hook=unique
            )
            require(
                is_object(identity)
                and identity.get("subject") == subject
                and isinstance(identity.get("roles"), list)
                and "openshell-admin" in identity["roles"],
                reason,
            )
            reason = "gateway-version"
            info = json.loads(
                run(*command, "gateway", "info", "-o", "json", env=env), object_pairs_hook=unique
            )
            require(is_object(info) and info.get("version") in (VERSION, VERSION[1:]), reason)
        except (OSError, ValueError, subprocess.SubprocessError):
            raise Blocked(reason) from None
        result["steps"]["gateway"] = "verified"
        args.account = dict(
            gateway=alias,
            endpoint=endpoint,
            issuer=issuer,
            audience=audience,
            gateway_id=sha256(endpoint.encode()).hexdigest(),
            workspace=args.workspace,
            client_id=os.getenv("AGENTWORKS_WORKER_CLIENT_ID", ""),
            principal=os.getenv("AGENTWORKS_WORKER_SUBJECT", ""),
            denied_workspace=os.getenv("AGENTWORKS_DENIED_WORKSPACE", ""),
        )
        require(
            args.account["client_id"] != client
            and args.account["principal"] != subject
            and args.worker_secret != args.admin_secret,
            "worker-account",
        )
        validate_account(args.account)
        yield env


def secure_url(value: object) -> re.Match[str] | None:
    return re.fullmatch(
        r"https://[A-Za-z0-9][A-Za-z0-9.-]*(?::[0-9]{1,5})?(?:/[A-Za-z0-9._~/-]*)?", value
    )


def validate_account(config: JsonObject) -> None:
    require(
        secure_url(config["endpoint"])
        and secure_url(config["issuer"])
        and config["gateway_id"] == sha256(config["endpoint"].encode()).hexdigest()
        and re.fullmatch("[A-Za-z0-9][A-Za-z0-9._-]{0,62}", config["gateway"])
        and all(
            re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,17}[a-z0-9])?", config[k])
            for k in ("workspace", "denied_workspace")
        )
        and config["workspace"] not in ("default", config["denied_workspace"])
        and all(
            re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9._:/@+|-]{0,255}", config[k])
            for k in ("client_id", "principal", "audience")
        ),
        "worker-account",
    )


def private_env(home: str, secret: str) -> dict[str, str]:
    return dict(
        HOME=home,
        PATH=os.environ["PATH"],
        OPENSHELL_NO_BROWSER="1",
        XDG_CONFIG_HOME=home + "/.config",
        XDG_CACHE_HOME=home + "/.cache",
        XDG_DATA_HOME=home + "/.local/share",
        OPENSHELL_OIDC_CLIENT_SECRET=secret,
        PYTHONDONTWRITEBYTECODE="1",
    )


def authenticate(binary: str, config: JsonObject, env: dict[str, str]) -> None:
    try:
        identity = json.loads(
            run(
                binary,
                "--gateway",
                config["gateway"],
                "--workspace",
                config["workspace"],
                "whoami",
                "-o",
                "json",
                env=env,
            ),
            object_pairs_hook=unique,
        )
    except (OSError, ValueError, subprocess.SubprocessError):
        raise Blocked("worker-account") from None
    require(
        is_object(identity)
        and identity.get("subject") == config["principal"]
        and identity.get("roles") == ["openshell-user"],
        "worker-account",
    )


def expiry(config: JsonObject, env: dict[str, str]) -> float:
    path = (
        Path(env["XDG_CONFIG_HOME"]) / "openshell/gateways" / config["gateway"] / "oidc_token.json"
    )
    try:
        cache = json.loads(path.read_bytes(), object_pairs_hook=unique)
        require(
            cache["client_credentials"] is True
            and cache["client_id"] == config["client_id"]
            and cache["issuer"] == config["issuer"]
            and type(cache["expires_at"]) is int,
            "worker-account",
        )
        return cache["expires_at"]
    except (KeyError, ValueError, OSError, TypeError):
        raise Blocked("worker-account") from None


@contextmanager
def worker(binary: str, config: JsonObject, secret: str) -> Iterator[dict[str, str]]:
    require(secret, "worker-account")
    validate_account(config)
    with tempfile.TemporaryDirectory() as home:
        env = private_env(home, secret)
        try:
            run(
                binary,
                "gateway",
                "add",
                "--name",
                config["gateway"],
                "--oidc-issuer",
                config["issuer"],
                "--oidc-client-id",
                config["client_id"],
                "--oidc-audience",
                config["audience"],
                config["endpoint"],
                env=env,
            )
        except (OSError, ValueError, subprocess.SubprocessError):
            raise Blocked("worker-account") from None
        authenticate(binary, config, env)
        yield env


@contextmanager
def administrator(args: Namespace) -> Iterator[dict[str, str]]:
    """Allow token refresh only in a disposable copy of approved public metadata."""
    require(args.admin_secret, "gateway-identity")
    with tempfile.TemporaryDirectory() as home:
        directory = Path(home) / ".config/openshell/gateways" / args.gateway
        directory.mkdir(parents=True)
        metadata = dict(
            name=args.gateway,
            gateway_endpoint=os.environ["AGENTWORKS_GATEWAY_ENDPOINT"],
            is_remote=True,
            gateway_port=0,
            auth_mode="oidc",
            oidc_client_id=os.environ["AGENTWORKS_ADMIN_CLIENT_ID"],
            oidc_issuer=os.environ["AGENTWORKS_GATEWAY_ISSUER"],
            oidc_audience=os.environ["AGENTWORKS_GATEWAY_AUDIENCE"],
        )
        (directory / "metadata.json").write_text(json.dumps(metadata))
        yield private_env(home, args.admin_secret)
