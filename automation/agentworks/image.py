"""Build the worker locally. Check private access and read back immutable registry digests."""

import json
import os
import re
import subprocess
import tempfile
import time
from hashlib import sha256
from pathlib import Path

from .hosted import Blocked, require
from .openshell import unique

REPOSITORY = r"[a-z0-9][a-z0-9.-]*\.[a-z]+(?::[0-9]+)?(?:/[a-z0-9][a-z0-9._-]*)+"
BASE_DIGEST = "sha256:ea11210fde94c6212a82f3e4305df718afaa8138e1276cf525ca9320322efbbf"


def base(env):
    path = env.get("AGENTWORKS_WORKER_BASE", "")
    require(re.fullmatch(REPOSITORY, path), "build")
    return path + "@" + BASE_DIGEST


def context():
    root = Path(__file__).parents[1] / "worker"
    files = ("Dockerfile", "jira.lock")
    require(
        not root.is_symlink() and all(not (root / name).is_symlink() for name in files), "build"
    )
    return {name: (root / name).read_bytes() for name in files}


def inputs(files, env=os.environ):
    return {
        name: sha256(data).hexdigest()
        for name, data in dict(files, base=base(env).encode()).items()
    }


def tag(build):
    return sha256(json.dumps(build, sort_keys=True).encode()).hexdigest()


def access(destination, gateway, owner):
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


def docker(*args, cwd=None, timeout=60):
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


def manifest(ref, *, optional=False):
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


def inspect(destination, build, gateway, owner, config=None, expected=None):
    approved = access(destination, gateway, owner)
    key = tag(build)
    if config and config["inputs"] == build:
        expected = config["image"].split("@")[1]
    digest = manifest(destination + ":" + key, optional=expected is None)
    if digest is None:
        return None
    require(digest == (expected or approved.get(key)), "registry")
    image = destination + "@" + digest
    require(manifest(image) == digest, "registry")
    return image


def plan(args, result, state, config, gateway):
    known = state.get("registry") or (config and config["image"].split("@")[0])
    destination = args.registry or known
    require(
        destination
        and re.fullmatch(REPOSITORY, destination)
        and (not known or known == destination),
        "registry",
    )
    build = inputs(context())
    current = inspect(
        destination, build, gateway["id"], result["observed"]["owner_id"], state.get("config")
    )
    if config and config["inputs"] == build:
        require(current == config["image"], "registry")
    state.update(registry=destination)
    result["steps"]["image"] = "reuse" if current else "build"
    return current, build


def ensure(state, gateway, build):
    destination = state["registry"]
    image = inspect(destination, build, gateway, state["owner_id"], state.get("config"))
    if not image:
        files = context()
        require(inputs(files) == build, "build")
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
        image = inspect(destination, build, gateway, state["owner_id"], expected=digest)
    return image
