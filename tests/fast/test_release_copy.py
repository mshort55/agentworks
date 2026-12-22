"""Check standalone CLI reconstruction without activating an installation."""

import json
from pathlib import Path

import pytest

from tools import ROOT, imports, organization, staging
from tools.install import release


@pytest.fixture
def staged(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> organization.Verified:
    monkeypatch.setattr(release, "BUILD", tmp_path)
    selection = organization.selection(
        json.loads((ROOT / "organization.example.json").read_bytes())
    )
    verified = organization.Verified(
        tmp_path,
        "a" * 40,
        {f"{folder}/SKILL.md": b"Synthetic" for folder in selection.skills.values()},
        selection,
    )
    skills = tmp_path / "plugin/skills"
    for name in (*imports.WORKER, "agentworks-guided"):
        staging.copy_skill(ROOT / "skills", name, skills)
    for name, content in verified.installed.items():
        path = tmp_path / "plugin" / name
        path.parent.mkdir(parents=True)
        path.write_bytes(content)
    staging.stage_runtime(ROOT, tmp_path / "cli", skills, selected=selection)
    return verified


def test_copy_reconstructs_complete_runtime(tmp_path: Path, staged: organization.Verified) -> None:
    destination = tmp_path / "release"
    pins = release.copy(destination, release.inputs(staged))
    assert pins and pins["release"] and pins["worker"]
    package = destination / "cli/automation/agentworks"
    assert (package / "recovery.py").is_file()
    assert {p.name for p in package.glob("*.py")} == {
        p.name for p in (ROOT / "automation/agentworks").glob("*.py")
    }


def test_rejects_substituted_bundle_path(tmp_path: Path, staged: organization.Verified) -> None:
    # Simulate a packaging error before the installer records the staged inputs.
    runtime = tmp_path / "cli/automation/agentworks/release.py"
    with runtime.open("a") as source:
        source.write('\nWORKFLOW = ".github/workflows/unexpected.yml"\n')
    with pytest.raises(ValueError, match="could not reconstruct"):
        release.copy(tmp_path / "release", release.inputs(staged))
