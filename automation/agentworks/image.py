"""Build the worker locally. Check private access and read back immutable registry digests."""

import json
import os
import re
import subprocess
import tempfile
import time
from argparse import Namespace
from collections.abc import Mapping
from hashlib import sha256
from pathlib import Path
from typing import NotRequired, TypedDict

from .contracts import ImageConfig as ImageConfig
from .hosted import Blocked, require
from .openshell import unique

REPOSITORY = r"[a-z0-9][a-z0-9.-]*\.[a-z]+(?::[0-9]+)?(?:/[a-z0-9][a-z0-9._-]*)+"
BASE_DIGEST = "sha256:ea11210fde94c6212a82f3e4305df718afaa8138e1276cf525ca9320322efbbf"
NUMBER = r"(?:0|[1-9][0-9]*)"
CODEX_VERSION = rf"{NUMBER}\.{NUMBER}\.{NUMBER}"


class PendingImage(TypedDict):
    inputs: dict[str, str]
    codex: str
    image: str | None


class State(TypedDict):
    pending_config: NotRequired[PendingImage]
    registry: NotRequired[str]
    config: NotRequired[ImageConfig | None]
    owner_id: int


class Plan(TypedDict):
    observed: dict[str, int]
    steps: dict[str, str]


def base(env: Mapping[str, str]) -> str:
    path = env.get("AGENTWORKS_WORKER_BASE", "")
    require(re.fullmatch(REPOSITORY, path), "build")
    return path + "@" + BASE_DIGEST


def context() -> dict[str, bytes]:
    root = Path(__file__).parents[1] / "worker"
    files = ("Dockerfile", "jira.lock")
    require(
        not root.is_symlink() and all(not (root / name).is_symlink() for name in files), "build"
    )
    return {name: (root / name).read_bytes() for name in files}


def inputs(files: Mapping[str, bytes], env: Mapping[str, str] = os.environ) -> dict[str, str]:
    return {
        name: sha256(data).hexdigest()
        for name, data in dict(files, base=base(env).encode()).items()
    }


def valid_inputs(build: Mapping[str, str], codex: str) -> bool:
    hashes = {"Dockerfile", "jira.lock", "base"}
    if set(build) != hashes:  # Older releases pinned Codex in the Dockerfile.
        hashes.add("codex_sha256")
        if (
            set(build) != hashes | {"codex_version"}
            or not re.fullmatch(CODEX_VERSION, build["codex_version"])
            or codex != "codex-cli " + build["codex_version"]
        ):
            return False
    return all(re.fullmatch("[0-9a-f]{64}", build[key]) for key in hashes)


def tag(build: Mapping[str, str]) -> str:
    return sha256(json.dumps(build, sort_keys=True).encode()).hexdigest()


def access(destination: str, gateway: str, owner: int) -> dict[str, str]:
    """Trust only an independently pinned, short-lived private ACL observation."""
    try:
        path = Path(os.environ["AGENTWORKS_REGISTRY_EVIDENCE"])
        require(
            path.is_absolute()
            and path.is_file()
            and not path.is_symlink()
            and not path.stat().st_mode & 0o077,
            "registry",
        )
        raw = path.read_bytes()
        require(sha256(raw).hexdigest() == os.environ["AGENTWORKS_REGISTRY_SHA256"], "registry")
        proof = json.loads(raw, object_pairs_hook=unique)
        require(
            proof["destination"] == destination
            and proof["owner_id"] == owner
            and proof["visibility"] == "private"
            and proof["docker_push"] == "allowed"
            and type(proof["observed"]) is int
            and type(proof["expires"]) is int
            and proof["observed"] <= time.time() < proof["expires"] <= proof["observed"] + 86400
            and isinstance(proof["builds"], dict),
            "registry",
        )
        require(
            proof["gateway_id"] == gateway
            and proof["gateway_permissions"] == ["pull"]
            and proof["gateway_pull"] == "allowed"
            and proof["gateway_push"] == "PermissionDenied",
            "pull",
        )
        return proof["builds"]
    except (ValueError, KeyError, TypeError, OSError):
        raise Blocked("registry") from None


def docker(
    *args: str | Path, cwd: str | None = None, timeout: float = 60
) -> subprocess.CompletedProcess[str]:
    # Keep provider values, OIDC and GitHub tokens out of the Docker process.
    env = {
        k: os.environ[k]
        for k in ("PATH", "HOME", "XDG_RUNTIME_DIR", "DOCKER_CONFIG")
        if k in os.environ
    }
    return subprocess.run(
        ["docker", "buildx", *args],
        capture_output=True,
        stdin=subprocess.DEVNULL,
        env=env,
        cwd=cwd,
        timeout=timeout,
        text=True,
    )


def manifest(ref: str, *, optional: bool = False) -> str | None:
    try:
        p = docker("imagetools", "inspect", ref)
        if (
            optional
            and p.returncode
            and p.stderr.strip() in (f"ERROR: {ref}: not found", f"ERROR: {ref}: manifest unknown")
        ):
            return None
        require(p.returncode == 0, "registry")
        (name,) = re.findall(r"^Name:[ \t]+(\S+)$", p.stdout, re.M)
        (digest,) = re.findall(r"^Digest:[ \t]+(\S+)$", p.stdout, re.M)
        require(name == ref and re.fullmatch(r"sha256:[0-9a-f]{64}", digest), "registry")
        return digest
    except (OSError, ValueError, subprocess.SubprocessError):
        raise Blocked("registry") from None


def inspect(
    destination: str,
    build: dict[str, str],
    gateway: str,
    owner: int,
    state: State,
    expected: str | None = None,
) -> str | None:
    approved = access(destination, gateway, owner)
    key = tag(build)
    config = state.get("config")
    pending = state.get("pending_config")
    pinned = pending["image"] if pending else None
    if config and config["inputs"] == build:
        expected = config["image"].split("@")[1]
    digest = manifest(destination + ":" + key, optional=expected is None and pinned is None)
    if digest is None:
        return None
    require(digest == (expected or approved.get(key)), "registry")
    image = destination + "@" + digest
    require(pinned is None or pinned == image, "registry")
    require(manifest(image) == digest, "registry")
    return image


def plan(
    args: Namespace,
    result: Plan,
    state: State,
    config: ImageConfig | None,
    gateway: Mapping[str, str],
) -> tuple[str | None, dict[str, str]]:
    known = state.get("registry") or (config and config["image"].split("@")[0])
    destination = args.registry or known or ""
    require(
        destination
        and re.fullmatch(REPOSITORY, destination)
        and (not known or known == destination),
        "registry",
    )
    build = inputs(context())
    pending = state.get("pending_config")
    if pending is not None:
        require(
            valid_inputs(pending["inputs"], pending["codex"])
            and build.items() <= pending["inputs"].items(),
            "build",
        )
        build = pending["inputs"]
    elif config and build.items() <= config["inputs"].items():
        build = config["inputs"]
    else:
        version, digest = codex_release("x86_64")
        build.update(codex_version=version, codex_sha256=digest)
    current = inspect(destination, build, gateway["id"], result["observed"]["owner_id"], state)
    if config and config["inputs"] == build:
        require(current == config["image"], "registry")
    state.update(registry=destination)
    result["steps"]["image"] = "reuse" if current else "build"
    return current, build


def ensure(state: State, gateway: str, build: dict[str, str]) -> str | None:
    if "registry" not in state:
        raise Blocked("registry")
    destination = state["registry"]
    image = inspect(destination, build, gateway, state["owner_id"], state)
    if not image:
        files = context()
        require(inputs(files).items() <= build.items(), "build")
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "context"
            root.mkdir()
            for name, data in files.items():
                (root / name).write_bytes(data)
            metadata = Path(tmp) / "metadata"
            try:
                built = docker(
                    "build",
                    "--platform",
                    "linux/amd64",
                    "--push",
                    "--metadata-file",
                    metadata,
                    "--build-arg",
                    "AGENTWORKS_BASE=" + base(os.environ),
                    "--build-arg",
                    "AGENTWORKS_BUILD=" + tag(build),
                    "--build-arg",
                    "CODEX_VERSION=" + build["codex_version"],
                    "--build-arg",
                    "CODEX_SHA256=" + build["codex_sha256"],
                    "--tag",
                    destination + ":" + tag(build),
                    root,
                    cwd=tmp,
                    timeout=1800,
                )
                require(built.returncode == 0, "build")
                digest = json.loads(metadata.read_bytes(), object_pairs_hook=unique)[
                    "containerimage.digest"
                ]
                require(re.fullmatch("sha256:[0-9a-f]{64}", digest), "build")
            except (OSError, KeyError, ValueError, TypeError, subprocess.SubprocessError):
                raise Blocked("build") from None
        image = inspect(destination, build, gateway, state["owner_id"], state, expected=digest)
    return image


def codex_release(arch: str) -> tuple[str, str]:
    """Resolve the current stable Codex version and package SHA-256 together."""
    require(arch in ("aarch64", "x86_64"), "build")
    try:
        response = subprocess.run(
            [
                "curl",
                "-q",
                "--fail",
                "--silent",
                "--header",
                "Cache-Control: no-cache",
                "https://api.github.com/repos/openai/codex/releases/latest",
            ],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            env={"PATH": os.environ["PATH"]},
            timeout=30,
            check=True,
        )
        release = json.loads(response.stdout, object_pairs_hook=unique)
        require(release["draft"] is False and release["prerelease"] is False, "codex-release")
        tag = release["tag_name"]
        require(re.fullmatch(rf"rust-v{CODEX_VERSION}", tag), "codex-release")
        name = f"codex-package-{arch}-unknown-linux-musl.tar.gz"
        (asset,) = (item for item in release["assets"] if item["name"] == name)
        digest = asset["digest"]
        require(asset["state"] == "uploaded", "codex-release")
        require(re.fullmatch("sha256:[0-9a-f]{64}", digest), "codex-release")
        return tag.removeprefix("rust-v"), digest.removeprefix("sha256:")
    except (Blocked, KeyError, OSError, TypeError, ValueError, subprocess.SubprocessError):
        raise Blocked("codex-release") from None
