"""Fixture-only deployment with caller-selected dependencies and no hosted installation."""

import json
import os
import shutil
import sys
from hashlib import sha256
from pathlib import Path

from .records import ROOT


def inputs(fleet_root):
    if not fleet_root:
        return None
    sys.path.insert(0, str(ROOT))
    try:
        from tools import fleet

        return fleet.load(fleet_root, root=ROOT)
    finally:
        sys.path.pop(0)


def identity(verified):
    if verified is None:
        return "synthetic"
    return sha256(json.dumps(verified.manifest, sort_keys=True).encode()).hexdigest()


def prepare(repo, verified):
    """Only the clean isolated checkout receives dependency files."""
    sys.path.insert(0, str(repo))
    try:
        from tools.fleet import REQUIRED_PATHS
        from tools.staging import stage_runtime

        for name in REQUIRED_PATHS:
            path = repo / name
            path.parent.mkdir(exist_ok=True, parents=True)
            sample = f"---\nname: {path.parent.name}\ndescription: Synthetic fixture\n---\n\nFixture for {name}\n"
            with path.open("xb") as out:
                out.write(verified.files[name] if verified else sample.encode())
        destination = repo.parent / "runtime"
        stage_runtime(
            repo,
            destination,
            repo / "skills",
            playground="dev/agentworks-playground",
            project="LAB",
            jira_source="https://github.com/example/jira-mcp.git#" + "a" * 40,
        )
        shutil.copytree(destination, repo, dirs_exist_ok=True)
    finally:
        sys.path.pop(0)


def install():
    """Register only the fixture plugin in this worker's disposable client home."""
    sys.path.insert(0, str(ROOT))
    try:
        from tools.install.plugin import register
        from tools.staging import MANIFESTS, copy_file

        plugin = ROOT.parent / "plugin"
        for name in MANIFESTS:
            copy_file(ROOT / name, plugin / name)
        shutil.copytree(ROOT / "skills", plugin / "skills")
        register(Path(os.environ["CODEX_HOME"]), plugin)
    finally:
        sys.path.pop(0)
