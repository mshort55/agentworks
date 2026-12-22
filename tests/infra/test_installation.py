"""Opt-in synthetic installer exercise with a file-backed Codex plugin substitute."""

import json
import os
import shutil
import subprocess
import sys
import tomllib
from pathlib import Path

from tests.connected.test_local import checkout
from tests.fast.test_planning import onboard
from tests.test_entries import snapshot
from tools import ROOT, organization
from tools.local import Environment

# Implement the two plugin operations the installer uses. Any other invocation fails.
PLUGIN = """#!/bin/sh
set -eu
cd "$CODEX_HOME"
case "$*" in
    "plugin marketplace add "*)
        printf '%s' "$4" > marketplace
        printf '[marketplaces.agentworks]\\nsource = "%s"\\n' "$4" > config.toml
        ;;
    "plugin add agentworks@agentworks")
        mkdir -p plugins/cache/agentworks/agentworks
        cp -R "$(cat marketplace)" plugins/cache/agentworks/agentworks/fixture
        printf '[plugins."agentworks@agentworks"]\\nenabled = true\\n' >> config.toml
        ;;
    *) exit 1 ;;
esac
"""


def test_install_plan_and_upgrade_in_private_home(tmp_path: Path) -> None:
    repo = checkout(tmp_path / "worktree")
    for name in (".agents/plugins", ".codex-plugin"):
        shutil.copytree(ROOT / name, repo / name)
    for name in ("LICENSE", "tasks.py", ".gitignore"):
        shutil.copyfile(ROOT / name, repo / name)

    local = Environment(repo)
    local.run("start")
    local.run("stop")
    home = local.home
    tools = home / "bin"
    tools.mkdir()
    env = local.env | {"PATH": os.pathsep.join((str(tools), os.defpath))}
    codex = tools / "codex"
    codex.write_text(PLUGIN)
    codex.chmod(0o700)
    for name in ("gh", "jira", "openshell"):
        tool = tools / name
        tool.write_text('#!/bin/sh\necho "$0" >> "$HOME/attempts"\nexit 1\n')
        tool.chmod(0o700)
    subprocess.run(["git", "init", "-q", "--template="], env=env, cwd=repo, check=True)

    def install(*args: str, error: str = "") -> str:
        result = subprocess.run(
            [sys.executable, "-IB", "-m", "invoke", "install", *args],
            cwd=repo,
            env=env,
            timeout=20,
            capture_output=True,
            text=True,
        )
        if error:
            assert result.returncode != 0 and error in result.stderr
        else:
            assert result.returncode == 0, result.stderr
        return result.stdout

    settings = home / ".codex/config.toml"
    settings.parent.mkdir(exist_ok=True)
    settings.write_text('model = "synthetic"\n')
    assert "independent planning only" in install()
    configured = settings.read_bytes()
    client = tomllib.loads(configured.decode())
    assert client["model"] == "synthetic"
    assert client["plugins"]["agentworks@agentworks"]["enabled"] is True
    command = home / ".local/bin/agentworks"
    assert not command.exists()
    (skills,) = (home / ".codex/plugins/cache/agentworks/agentworks").glob("*/skills")
    names = [p.parent.name for p in skills.glob("*/SKILL.md")]
    assert "agentworks-guided" not in names
    before = snapshot(local.source)
    for intent, suggestion in (
        ("plan", "$agentworks:grill-with-docs"),
        ("guided", "verified private inputs"),
    ):
        advice = subprocess.check_output(
            [sys.executable, "-ISB", skills / "ask-agentworks/recommend.py"],
            input=json.dumps(dict(intent=intent, skills=names)),
            cwd=local.source,
            env=env,
            text=True,
            timeout=5,
        )
        assert suggestion in advice
    assert snapshot(local.source) == before
    onboard(local.source, skills / "agentworks-setup/interview.py", env)
    assert not (home / "attempts").exists()

    # Install delivery from a reviewed synthetic Git commit, even after the
    # organization checkout moves. Keep the release on disk for a failed upgrade.
    org = tmp_path / "organization"
    manifest = repo / organization.MANIFEST
    shutil.copyfile(ROOT / "organization.example.json", manifest)
    for path in json.loads(manifest.read_bytes())["files"]:
        file = org / path
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(f"---\nname: {file.parent.name}\ndescription: Example\n---\nPinned\n")

    def git(*args: str) -> str:
        return subprocess.check_output(
            ["git", *args], cwd=org, env=env, text=True, timeout=5
        ).strip()

    git("init", "-q", "--template=")
    git("add", "skills")
    git("commit", "-qm", "Synthetic inputs")
    revision = git("rev-parse", "HEAD")
    assert organization.pin(revision, org, root=repo, confirm=lambda preview: revision in preview)
    name = "skills/example-architecture/SKILL.md"
    pinned = (org / name).read_bytes()
    (org / name).write_bytes(pinned + b"Edited\n")
    git("commit", "-qam", "Newer organization skill")
    assert "Guided and Automated" in install("--org-root", str(org))
    assert (skills.parent / name).read_bytes() == pinned
    active = command.resolve(strict=True)
    assert (active.parents[1] / name).read_bytes() == pinned

    reviewed = manifest.read_bytes()
    bad = json.loads(reviewed)
    bad["files"][name] = "f" * 64
    manifest.write_text(json.dumps(bad))
    install(error="digest mismatch")
    assert command.resolve(strict=True) == active
    assert settings.read_bytes() == configured
    assert (skills.parent / name).read_bytes() == pinned

    manifest.write_bytes(reviewed)
    with (repo / "bin/agentworks").open("a") as script:
        script.write("\n# New release\n")
    assert "Installed and verified" in install()
    assert command.resolve(strict=True) != active
    assert "New release" in command.read_text()
    assert settings.read_bytes() == configured
    for directory in (org, repo / "automation", repo / "bin", repo / "skills"):
        directory.rename(tmp_path / (directory.name + "-away"))
    result = subprocess.run(
        [command, "submit", "--plan", "plan.md", "--file", "plan.md", "--target", "local/source"],
        env=env,
        cwd=local.source,
        input="n\n",
        text=True,
        capture_output=True,
        timeout=5,
    )
    assert result.returncode == 1 and "Submission cancelled" in result.stderr
    assert (skills.parent / name).read_bytes() == pinned
    assert not (home / "attempts").exists()
