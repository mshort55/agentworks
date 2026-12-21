"""Gather evidence from the disposable local installation without recording skill content."""

from __future__ import annotations

import base64
import json
import os
import re
import runpy
import sys
from hashlib import sha256
from pathlib import Path
from typing import TYPE_CHECKING

from ..records import ROOT, Assessment, Check, Observation, Shared
from ..staging import install

if TYPE_CHECKING:
    from skill_inputs import SkillInputs


SKILLS = ROOT / "skills"
IMPORTS = ROOT / "tools/imports"


def routing(installed: set[str]) -> bool:
    """Compare actual named invocations with the intended plugin and Worker audiences."""
    from automation.agentworks import release
    from tools import imports

    calls: dict[str, set[str]] = {name: set(imports.CALLS.get(name, ())) for name in imports.SKILLS}
    for name in imports.SETUP_REFERENCES:
        calls[name].add("agentworks-setup")
    common = {"ask-agentworks", "agentworks-setup", "retro"}
    calls["agentworks-guided"] = common | set(release.DIRECT) | {"agentworks-guided"}
    calls["agentworks-automated"] = common
    calls["agentworks-setup"] = {"writing-for-agents"}
    calls["ask-agentworks"] = {
        "agentworks-setup",
        "agentworks-guided",
        "agentworks-automated",
        "grill-with-docs",
        "prototype",
        "to-spec",
        "to-tickets",
    }
    for name, targets in calls.items():
        text = (SKILLS / name / "SKILL.md").read_text()
        if (
            not targets <= installed
            or set(re.findall(r"\$agentworks:([a-z][a-z0-9-]*)", text)) != targets
        ):
            return False
    return True


def distribution(key: str) -> dict[str, bool]:
    from automation.agentworks import release
    from tools import imports
    from tools.imports.generate import NOTICE_HASH, validate

    template = IMPORTS / "templates"
    folders = [SKILLS / name for name in imports.SKILLS] + [template]
    files = {
        str(p.relative_to(ROOT)): p.read_bytes()
        for folder in folders
        for p in folder.rglob("*")
        if p.is_file()
    }
    manifest = json.loads((IMPORTS / "distribution.json").read_bytes())
    license_text = (template / "LICENSE").read_bytes()
    notice = (IMPORTS / "HumanLayer-LICENSE").read_bytes()
    facts = dict(
        selection=len(imports.SKILLS) == 22 and imports.REVISION == release.MATT,
        distribution=len(files) == 87
        and {name: sha256(data).hexdigest() for name, data in files.items()} == manifest,
        licenses=license_text.startswith(b"MIT License")
        and sha256(notice).hexdigest() == NOTICE_HASH
        and all(
            files[f"skills/{name}/LICENSE"]
            == license_text + (b"\n" + notice if name == "pr" else b"")
            for name in imports.SKILLS
        )
        and bool(files["skills/pr/CREDITS.md"]),
    )
    if key == "catalog.diagnosis":
        validate(files)
        del files["skills/tdd/SKILL.md"]
        facts["rejected"] = False
        try:
            validate(files)
        except ValueError as error:
            facts["rejected"] = "tdd" in str(error)
    return facts


def worker(selection: SkillInputs) -> dict[str, bool]:
    from automation.agentworks import release
    from tools import imports

    binary = release.worker(SKILLS)
    bundle = json.loads(binary)
    expected = selection["files"]
    support = [
        name
        for name in expected
        if name.startswith(selection["roles"]["issues"] + "/") and not name.endswith("/SKILL.md")
    ]
    callers: set[str] = set()
    for name in ("delivery", "followup", "integration", "review"):
        text = (ROOT / f"automation/agentworks/{name}.py").read_text()
        callers.update(re.findall(r"\$([a-z][a-z0-9-]*)", text))
    return dict(
        pin=sha256(binary).hexdigest() == release.WORKER_SHA256,
        worker_files=bundle.keys() == expected.keys()
        and all(
            base64.b64decode(bundle[name], validate=True) == (SKILLS / name).read_bytes()
            and sha256((SKILLS / name).read_bytes()).hexdigest() == digest
            for name, digest in expected.items()
        ),
        templates=all((SKILLS / name).stat().st_size for name in support),
        roles=callers == set(release.DIRECT)
        and callers | {"codebase-design"} <= set(release.WORKER)
        and sorted(release.WORKER) == selection["worker"]
        and set(imports.WORKER) <= set(release.WORKER)
        and "pinned `codebase-design`" in (SKILLS / "tdd/SKILL.md").read_text()
        and "Worker must report the gap and stop" in (SKILLS / "code-review/SKILL.md").read_text(),
    )


def advice(key: str, names: list[str]) -> bool:
    recommend = runpy.run_path(str(SKILLS / "ask-agentworks/recommend.py"))["recommend"]
    if key == "advice.availability":
        return "verified private inputs" in recommend("guided", names) and (
            "setup --plan" in recommend("automated", names, verified=True, cli=True)
        )
    if key == "advice.tracks":
        return "each PR publication separately" in recommend("guided", names, verified=True) and (
            "unattended implementation, publication and review"
            in recommend("automated", names, verified=True, cli=True, hosted=True)
        )
    reply = recommend("guided", ["tdd"], verified=True)
    return "Restore the Guided plugin" in reply and "$agentworks:" not in reply


def onboarding(key: str) -> dict[str, bool]:
    from tools import imports

    folder = SKILLS / "agentworks-setup"
    guide = (folder / "SKILL.md").read_text()
    manifest = json.loads((IMPORTS / "distribution.json").read_bytes())
    templates = (*imports.TEMPLATES, "LICENSE")
    matched = all(
        f"(templates/{name})" in guide
        and sha256((folder / "templates" / name).read_bytes()).hexdigest()
        == manifest[f"tools/imports/templates/{name}"]
        for name in templates
    )
    helper = runpy.run_path(str(folder / "interview.py"))
    interview = helper["interview"]
    known = list(helper["QUESTIONS"])
    if key == "planning.team-guides":
        result = interview(known=known, conflicts=["review"])
        evidence = set(result["questions"]) == {"review"} and not result["preview"]
    elif key == "planning.reuse":
        result = interview(known=known, changes={"AGENTS.md": ["current", "current"]})
        evidence = result == {"questions": {}, "preview": ""}
    elif key == "planning.shared-decisions":
        changes = {"AGENTS.md": ["before", "after"]}
        preview = interview(known=known, changes=changes)["preview"]
        declined = interview(known=known, changes=changes, approved_preview="")
        accepted = interview(known=known, changes=changes, approved_preview=preview)
        evidence = (
            "-before" in preview
            and "+after" in preview
            and (
                "No edits approved" in declined["preview"]
                and "Preview matches" in accepted["preview"]
            )
        )
    elif key == "planning.ignored-drafts":
        evidence = "git ls-files -- .scratch" in guide and "git check-ignore" in guide
    else:
        evidence = "current branch" in guide and "without a setup receipt" in guide
    return dict(onboarding_templates=matched, guidance=evidence)


def run(check: Check, shared: Shared) -> dict[str, bool]:
    sys.path.insert(0, str(ROOT))
    try:
        from skill_inputs import expected as inputs

        from tools import staging

        key = check["id"]
        names = sorted(path.parent.name for path in SKILLS.glob("*/SKILL.md"))
        selection = inputs()
        expected = sorted((*staging.PLANNING, *staging.DELIVERY, *selection["roles"].values()))
        facts = dict(
            inventory=names == expected and len(set(names)) == len(expected),
            routing=routing(set(names)),
        )
        if key.startswith(("imports.", "catalog.")):
            facts.update(distribution(key))
        elif key.startswith(("assembly.", "knowledge.", "installation.")):
            facts.update(worker(selection))
            if key == "installation.developer-set":
                install()
                (path,) = Path(os.environ["CODEX_HOME"]).glob(
                    "plugins/cache/agentworks/agentworks/*/skills"
                )
                facts["registered"] = (
                    sorted(p.parent.name for p in path.glob("*/SKILL.md")) == names
                )
                facts["contents"] = all(
                    p.read_bytes() == (path / p.relative_to(SKILLS)).read_bytes()
                    for p in SKILLS.rglob("*")
                    if p.is_file()
                )
        elif key.startswith("advice."):
            facts["advice"] = advice(key, names)
        else:
            facts.update(onboarding(key))
        return facts
    finally:
        sys.path.pop(0)


def review(check: Check, data: Observation) -> Assessment:
    key = check["id"]
    required = {"inventory", "routing"}
    if key.startswith(("imports.", "catalog.")):
        required.update(("selection", "distribution", "licenses"))
        if key == "catalog.diagnosis":
            required.add("rejected")
    elif key.startswith(("assembly.", "knowledge.", "installation.")):
        required.update(("pin", "worker_files", "templates", "roles"))
        if key == "installation.developer-set":
            required.update(("registered", "contents"))
    elif key.startswith("advice."):
        required.add("advice")
    else:
        required.update(("onboarding_templates", "guidance"))
    if not isinstance(data, dict) or not required <= data.keys():
        return "missing", "Incomplete local proof", "Collect the missing observations."
    failed = sorted(name for name in required if data[name] is not True)
    if failed:
        return "failed", "Check " + ", ".join(failed), "Inspect the staged inputs and local guide."
    if key in {
        "imports.pinned-selection",
        "catalog.attribution",
        "catalog.diagnosis",
        "installation.developer-set",
        "assembly.worker-author",
        "assembly.worker-roles",
    }:
        return "passed", check["expected"], "Applies only to the recorded fixture inputs."
    return "partial", "Local prerequisites verified.", check["proof"] + " See features/local.md."
