"""Assemble local copies. No development dependency is needed by the installed CLI."""

import hashlib
import json
import os
import re
import shutil
import tempfile
from pathlib import Path

from automation.agentworks import intake, release
from tools import BUILD, ROOT, imports, organization

PLANNING = (*imports.SKILLS, "agentworks-setup", "ask-agentworks")
DELIVERY = ("agentworks-guided", "agentworks-automated")
MANIFESTS = (".codex-plugin/plugin.json", ".agents/plugins/marketplace.json")


def copy_file(source, destination):
    if source.is_symlink() or not source.is_file():
        raise ValueError("Required input missing or unsafe")
    destination.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(source, destination)
    destination.chmod(0o700 if source.stat().st_mode & 0o111 else 0o600)


def copy_skill(skills, name, destination):
    source = skills / name
    if skills.is_symlink() or source.is_symlink() or not (source / "SKILL.md").is_file():
        raise ValueError(f"Missing or unsafe skill {name}")
    for path in source.rglob("*"):
        if path.is_symlink():
            raise ValueError(f"Unsafe dependency in {name}")
        if not path.is_dir() and "__pycache__" not in path.parts:
            copy_file(path, destination / path.relative_to(skills))


def verify_imports(skills):
    """Validate staged upstream bytes, including the copies used by onboarding."""
    expected = json.loads((ROOT / "tools/imports/distribution.json").read_bytes())
    roots = {f"skills/{name}": skills / name for name in imports.SKILLS}
    roots["tools/imports/templates"] = skills / "agentworks-setup/templates"
    actual = {
        f"{name}/{path.relative_to(root)}": hashlib.sha256(path.read_bytes()).hexdigest()
        for name, root in roots.items()
        for path in root.rglob("*")
        if path.is_file()
    }
    if actual != expected:
        raise ValueError("Staged public imports differ from the reviewed distribution")


def substitute(path, marker, replacement):
    source = path.read_text()
    if source.count(marker) != 1:
        raise ValueError(f"Unexpected staging input {path.name}")
    path.write_text(source.replace(marker, replacement))


def bind_roles(path, selected):
    """Resolve public capability names only in staged agentworks instructions."""
    names = selected.names
    text = path.read_text()
    resolved = re.sub(r"(?<![a-z0-9-])org-([a-z][a-z0-9-]*)", lambda match: names[match[1]], text)
    if resolved != text:
        path.write_text(resolved)


def stage_runtime(
    root, destination, skills, *, selected=None, playground="", project="", jira_source=""
):
    """Copy the runtime from the public tree and bind the verified local inputs."""
    if (playground or project) and not (
        re.fullmatch(r"[a-zA-Z0-9-]+/[a-zA-Z0-9_.-]+", playground)
        and playground.split("/")[1] not in (".", "..")
        and intake.jira_project(project)
    ):
        raise ValueError("Configure a Playground owner/repository and Jira project together")
    if jira_source and not re.fullmatch(
        r"https://github\.com/[A-Za-z0-9-]+/[A-Za-z0-9_.-]+\.git#[0-9a-f]{40}", jira_source
    ):
        raise ValueError("Use a reviewed HTTPS Jira MCP Git source pinned to a full commit")
    if destination.is_symlink() or (destination.exists() and any(destination.iterdir())):
        raise ValueError("Use an empty runtime stage")
    for path in (
        "bin/agentworks",
        "automation/bootstrap.py",
        "automation/worker/Dockerfile",
        "automation/worker/jira.lock",
        "automation/agentworks.yml",
        "automation/agentworks-watch.yml",
        "automation/agentworks-recover.yml",
        *(f"automation/agentworks/{name}.py" for name in release.MODULES),
        "LICENSE",
    ):
        copy_file(root / path, destination / path)
    runtime = destination / "automation/agentworks"
    worker = release.WORKER
    if selected:
        worker = (*imports.WORKER, *selected.worker_names)
        for name in ("delivery", "followup", "gateway", "integration", "review", "release"):
            bind_roles(runtime / f"{name}.py", selected)
        substitute(
            runtime / "release.py", 'WORKER = (*DIRECT, "codebase-design")', f"WORKER = {worker!r}"
        )
    for name in (*worker, "agentworks-guided"):
        copy_skill(skills, name, destination / "skills")
    digest = hashlib.sha256(release.encode_worker(destination / "skills", worker)).hexdigest()
    substitute(runtime / "release.py", 'WORKER_SHA256 = ""', f'WORKER_SHA256 = "{digest}"')
    for key, value in (("PLAYGROUND", playground), ("PLAYGROUND_PROJECT", project)):
        substitute(runtime / "intake.py", f'{key} = ""', f"{key} = {json.dumps(value)}")
    if jira_source:
        substitute(
            destination / "automation/worker/Dockerfile",
            "ARG JIRA_SOURCE\nADD ${JIRA_SOURCE}",
            f"ADD {jira_source}",
        )
    return digest


def deployment():
    path = Path.home() / ".config/agentworks/deployment.json"
    if path.is_symlink():
        raise ValueError("Use a private regular deployment settings file")
    if not path.exists():
        return {}
    data = json.loads(path.read_bytes(), object_pairs_hook=organization._unique)
    if (
        not isinstance(data, dict)
        or set(data) - {"playground", "project", "jira_source"}
        or not all(isinstance(v, str) for v in data.values())
    ):
        raise ValueError("Check deployment.json settings")
    return data


def check_build_directory():
    if BUILD.is_symlink() or (BUILD.exists() and not BUILD.is_dir()):
        raise ValueError("Expected a local .build directory")


def build(org_root="", *, saved=None):
    check_build_directory()
    BUILD.mkdir(mode=0o700, exist_ok=True)
    if BUILD.stat().st_uid != os.getuid() or BUILD.stat().st_mode & 0o022:
        raise ValueError("Use an owned .build directory without shared write access")
    BUILD.chmod(0o700)
    try:
        verified = organization.assemble(org_root, saved=saved)
    except organization.MissingOrganization as error:
        print(f"Independent planning only. Guided and Automated unavailable. {error}")
        verified = None
    with tempfile.TemporaryDirectory(dir=BUILD) as tmp:
        stage = Path(tmp)
        plugin = stage / "plugin"
        plugin.mkdir(mode=0o700)
        for name in (*MANIFESTS, "LICENSE"):
            copy_file(ROOT / name, plugin / name)
        skills = plugin / "skills"
        for name in PLANNING + (DELIVERY if verified else ()):
            copy_skill(ROOT / "skills", name, skills)
        verify_imports(skills)
        if verified:
            bind_roles(skills / "agentworks-guided/SKILL.md", verified.selection)
            for name, data in verified.installed.items():
                target = plugin / name
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(data)
                target.chmod(0o600)
            (stage / "cli").mkdir(mode=0o700)
            stage_runtime(ROOT, stage / "cli", skills, selected=verified.selection, **deployment())
        for name in ("plugin", "cli"):
            output = BUILD / name
            if output.is_symlink():
                raise ValueError("Unsafe build output")
            if output.exists():
                output.rename(stage / ("old-" + name))
            if (stage / name).exists():
                (stage / name).rename(output)
    return verified


def clean():
    check_build_directory()
    organization.clean()
    for name in ("plugin", "cli"):
        path = BUILD / name
        if path.is_symlink():
            raise ValueError("Unsafe build output")
        if path.exists():
            shutil.rmtree(path)
