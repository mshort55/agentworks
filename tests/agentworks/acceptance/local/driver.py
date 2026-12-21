"""Gather only non-content observations from the disposable local installation."""

from hashlib import sha256
import json
import os
from pathlib import Path
import sys

from ..records import ROOT
from ..staging import install


def run(check, shared):
    sys.path.insert(0, str(ROOT))
    try:
        from tools import imports, fleet, staging
        from automation.agentworks import release

        key = check["id"]
        skills = ROOT / "skills"
        public = sorted(imports.SKILLS)
        names = sorted(path.parent.name for path in skills.glob("*/SKILL.md"))
        expected = sorted((*staging.PLANNING, *staging.DELIVERY, *fleet.SKILLS))
        facts = dict(
            public=public,
            expected=expected,
            installed=names,
            closure=all(set(deps) <= set(names) for deps in imports.CALLS.values()),
        )
        if key.startswith(("imports.", "catalog.")):
            facts["notices"] = [
                name for name in public if (skills / name / "LICENSE").stat().st_size
            ]
            facts["names"] = [
                name
                for name in public
                if (skills / name / "SKILL.md").read_text().startswith(f"---\nname: {name}\n")
            ]
            facts["humanlayer"] = (ROOT / "tools/imports/HumanLayer-LICENSE").read_bytes() in (
                skills / "pr/LICENSE"
            ).read_bytes()
            if key == "catalog.diagnosis":
                from tools.imports.generate import validate

                files = {
                    f"skills/{name}/SKILL.md": (skills / name / "SKILL.md").read_bytes()
                    for name in public
                }
                del files["skills/tdd/SKILL.md"]
                try:
                    validate(files)
                except ValueError as error:
                    facts["rejected"] = "tdd" in str(error)
        elif key.startswith(("assembly.", "knowledge.", "installation.")):
            binary = release.worker(skills)
            worker = json.loads(binary)
            facts.update(
                worker=sorted({name.split("/")[0] for name in worker}),
                count=len(worker),
                verified=sha256(binary).hexdigest() == release.WORKER_SHA256,
                supporting="jira-guidelines/templates/bug.md" in worker
                and "tdd/tests.md" in worker,
            )
            if key == "installation.developer-set":
                install()
                (path,) = Path(os.environ["CODEX_HOME"]).glob(
                    "plugins/cache/agentworks/agentworks/*/skills"
                )
                facts["registered"] = sorted(p.parent.name for p in path.glob("*/SKILL.md"))
        else:
            skill = "ask-agentworks" if key.startswith("advice.") else "agentworks-setup"
            facts["guidance"] = sha256((skills / skill / "SKILL.md").read_bytes()).hexdigest()
        return facts
    finally:
        sys.path.pop(0)


def review(check, data):
    key = check["id"]
    if data["expected"] != data["installed"] or len(data["installed"]) != 31 or not data["closure"]:
        return (
            "failed",
            "Staged skill inventory or dependency closure differs",
            "Inspect the staged names.",
        )
    if key.startswith(("catalog.", "imports.")):
        if (
            len(data["public"]) != 22
            or data["notices"] != data["public"]
            or data["names"] != data["public"]
            or not data["humanlayer"]
        ):
            return (
                "failed",
                "Missing public input or attribution",
                "Reconcile public import metadata.",
            )
        if key == "catalog.diagnosis" and not data.get("rejected"):
            return "failed", "Incomplete selection accepted", "Review generation validation."
    if "worker" in data and (
        len(data["worker"]) != 10
        or data["count"] != 42
        or not data["verified"]
        or not data["supporting"]
    ):
        return "failed", "Worker release differs from its pin", "Inspect staged inputs."
    if key == "installation.developer-set" and data.get("registered") != data["expected"]:
        return (
            "failed",
            "Registration did not expose the expected names",
            "Inspect plugin contents.",
        )
    if key in {"installation.developer-set", "catalog.diagnosis", "assembly.worker-author"}:
        return "passed", check["expected"], "Disposable fixture only."
    return (
        "partial",
        "Verified local inventory only.",
        check["expected"] + " Collect independent behavior evidence.",
    )
