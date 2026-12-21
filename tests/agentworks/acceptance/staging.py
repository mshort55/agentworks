"""Fixture-only deployment with caller-selected dependencies and no hosted installation."""

from __future__ import annotations

import json
import os
import shutil
import sys
from hashlib import sha256
from pathlib import Path
from typing import TYPE_CHECKING

from .records import ROOT

if TYPE_CHECKING:
    from tools.organization import Verified


def inputs(org_root: str | None) -> Verified | None:
    if not org_root:
        return None
    sys.path.insert(0, str(ROOT))
    try:
        from tools import organization

        return organization.load(org_root, root=ROOT)
    finally:
        sys.path.pop(0)


def identity(verified: Verified | None) -> str:
    if verified is None:
        return "synthetic"
    return sha256(json.dumps(verified.manifest, sort_keys=True).encode()).hexdigest()


def prepare(repo: Path, verified: Verified | None) -> None:
    """Only the clean isolated checkout receives dependency files."""
    sys.path.insert(0, str(repo))
    try:
        from tools import imports, organization
        from tools.staging import bind_roles, stage_runtime

        if verified:
            selected, files = verified.selection, verified.installed
        else:
            example = json.loads((repo / "organization.example.json").read_bytes())
            selected = organization.selection(example)
            files: dict[str, bytes] = {}
            for name in example["files"]:
                target = selected.installed(name)
                sample = f"---\nname: {target.split('/')[1]}\ndescription: Synthetic fixture\n---\n\nFixture for {name}\n"
                files[target] = sample.encode()
        for name, content in files.items():
            path = repo / name
            path.parent.mkdir(exist_ok=True, parents=True)
            with path.open("xb") as out:
                out.write(content)
        bind_roles(repo / "skills/agentworks-guided/SKILL.md", selected)
        # Independent expectations for the isolated fixtures, never part of the release.
        public = json.loads((repo / "tools/imports/distribution.json").read_bytes())
        private = {name: sha256(data).hexdigest() for name, data in files.items()}
        worker = sorted((*imports.WORKER, *selected.worker_names))
        expected = {
            name.removeprefix("skills/"): digest
            for name, digest in (public | private).items()
            if name.startswith("skills/") and name.split("/")[1] in worker
        }
        record = dict(roles=selected.names, worker=worker, files=expected)
        with (repo / "tests/agentworks/skill-inputs.json").open("x") as out:
            json.dump(record, out)
        destination = repo.parent / "runtime"
        stage_runtime(
            repo,
            destination,
            repo / "skills",
            selected=selected,
            playground="dev/agentworks-playground",
            project="LAB",
            jira_source="https://github.com/example/jira-mcp.git#" + "a" * 40,
        )
        shutil.copytree(destination, repo, dirs_exist_ok=True)
    finally:
        sys.path.pop(0)


def install() -> None:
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
