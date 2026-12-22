"""Build immutable release directories. Keep the active CLI and plugin on one pointer."""

import hashlib
import json
import os
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import TypedDict

from automation.agentworks.release import MODULES
from tools import BUILD
from tools.imports import WORKER
from tools.organization import Manifest, Verified

COMMAND = Path("cli/bin/agentworks")

# Compare the standalone CLI's output with the source module allowlist and
# required generated files, shared helpers and Actions workflows.
BUNDLE_PATHS = (
    *(f"agentworks/{name}.py" for name in MODULES),
    "bootstrap.py",
    "factory.json",
    "worker.json",
    "agentworks/observe.py",
    "agentworks/destination.py",
    ".github/workflows/agentworks.yml",
    ".github/workflows/agentworks-watch.yml",
    ".github/workflows/agentworks-recover.yml",
)


type Inventory = dict[str, list[str | bool]]


class Inputs(TypedDict):
    files: dict[str, Inventory]
    organization: Manifest | None
    checkout: str | None


def inventory(tree: Path) -> Inventory:
    """Compare all regular files including executable bits, rejecting symlink traversal."""
    if tree.is_symlink() or not tree.is_dir():
        raise ValueError("Expected a real release directory.")
    records: Inventory = {}
    for path in tree.rglob("*"):
        if path.is_symlink() or not (path.is_file() or path.is_dir()):
            raise ValueError("Only regular files are allowed in a release.")
        if path.is_file():
            records[str(path.relative_to(tree))] = [
                hashlib.sha256(path.read_bytes()).hexdigest(),
                bool(path.stat().st_mode & 0o111),
            ]
    return records


def inputs(verified: Verified | None) -> Inputs:
    """Private receipt fields used to decide if an upgrade is needed."""
    trees = {"plugin": inventory(BUILD / "plugin")}
    if verified is not None:
        trees["cli"] = inventory(BUILD / "cli")
        for source, digest in verified.manifest["files"].items():
            name = verified.selection.installed(source)
            scopes = (
                ("plugin", "cli")
                if Path(name).parts[1] in verified.selection.worker_names
                else ("plugin",)
            )
            if any(name not in trees[scope] or trees[scope][name][0] != digest for scope in scopes):
                raise ValueError("The staged files differ from the verified private inputs.")
    return {
        "files": trees,
        "organization": verified.manifest if verified else None,
        "checkout": str(verified.checkout) if verified else None,
    }


def _validate_cli(root: Path, record: Inputs, manifest: Manifest) -> dict[str, str]:
    """Reconstruct a dummy release using the standalone runtime without uv or Invoke."""
    command = root / COMMAND
    if not command.is_file() or not os.access(command, os.X_OK):
        raise ValueError("The staged agentworks command must be executable.")
    script = """
import json, sys
sys.path.insert(0, 'automation')
from agentworks import release
expected = json.load(sys.stdin)
if sorted(release.WORKER) != sorted(expected['skills']):
    raise ValueError()
bundle = release.bundle({})
if sorted(bundle) != sorted(expected['paths']):
    raise ValueError()
if sorted(json.loads(bundle['worker.json'])) != sorted(expected['files']):
    raise ValueError()
print(json.dumps({'release': release.pin(bundle), 'worker': release.WORKER_SHA256}))
"""
    from tools.organization import selection

    names = (*WORKER, *selection(manifest).worker_names)
    files = [
        name.removeprefix("skills/")
        for name in record["files"]["cli"]
        if name.startswith("skills/") and name.split("/")[1] in names
    ]
    try:
        output = subprocess.check_output(
            ["python3", "-IB", "-c", script],
            input=json.dumps(dict(skills=names, files=files, paths=BUNDLE_PATHS)).encode(),
            cwd=root / "cli",
            stderr=subprocess.DEVNULL,
            timeout=30,
            env={"PATH": os.environ["PATH"]},
        )
    except (subprocess.CalledProcessError, subprocess.TimeoutExpired):
        raise ValueError(
            "The installed CLI could not reconstruct its Worker and release."
        ) from None
    return json.loads(output)


def copy(root: Path, record: Inputs) -> dict[str, str] | None:
    """Copy only the new build, then compare it before registration."""
    for name, expected in record["files"].items():
        target = root / name
        shutil.copytree(BUILD / name, target, symlinks=True)
        if inventory(target) != expected:
            raise ValueError("Release contents changed while installing.")
    if record["organization"]:
        return _validate_cli(root, record, record["organization"])
    return None


def switch(current: Path, release: Path) -> None:
    """Activate both verified copies with one atomic filesystem operation."""
    with tempfile.TemporaryDirectory(dir=current.parent) as scratch:
        swap = Path(scratch) / "next"
        swap.symlink_to(release, target_is_directory=True)
        os.replace(swap, current)
