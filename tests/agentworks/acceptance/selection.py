"""Selection, read-only diagnosis and one count per check."""

import importlib.util
import json
import shutil
import subprocess
from argparse import Namespace
from collections import Counter
from typing import NotRequired, TypedDict

from .records import SKILL, Assessment, Check, Result, catalog

SCOPES = ("original", "setup", "interaction", "journey", "control")
QUICK = "bin/verify-agentworks list --json"
AUTHORITY = "Controlled fixtures only. No live service access or external changes."
HUMAN = [
    "Separate live authorization and product approvals",
    "Notification receipt and offline operation",
    "Two-developer isolation",
    "Inspect four current PRs and merge one Guided PR",
]


class Counts(TypedDict):
    planned: int
    selected: int
    completed: int
    passed: int
    outstanding: int
    states: dict[str, int]


type Coverage = dict[str, Counts | dict[str, dict[str, int]]]


class Report(TypedDict):
    state: str
    reason: str
    authority: str
    selection: dict[str, str]
    coverage: Coverage
    results: list[Result]
    skill: str
    next_action: str
    pending_decisions: list[str]
    remaining: NotRequired[list[str]]
    run: NotRequired[str]
    mode: NotRequired[str]
    owner: NotRequired[int]
    evidence: NotRequired[str]


def query(args: Namespace) -> dict[str, str]:
    for key in ("check", "group", "feature", "suite", "search"):
        if getattr(args, key):
            return {key: getattr(args, key)}
    return {}


def select(selection: dict[str, str]) -> list[Check]:
    def matches(c: Check) -> bool:
        if "search" in selection:
            return selection["search"].casefold() in json.dumps(c).casefold()
        if "check" in selection:
            return c["id"] == selection["check"]
        if "feature" in selection:
            return selection["feature"] in c["features"]
        if "group" in selection:
            return c["group"] == selection["group"]
        return selection.get("suite") != "isolated" or c["mode"] != "live"

    checks = [c for c in catalog().values() if matches(c)]
    return sorted(
        checks,
        key=lambda c: (SCOPES.index(c["scope"]), c.get("position", 0), c["group"], c["step"]),
    )


def exact(selection: dict[str, str]) -> list[Check]:
    if set(selection) != {"check"}:
        raise ValueError("Execution requires one exact --check ID.")
    checks = select(selection)
    if len(checks) != 1 or checks[0]["id"] != selection["check"]:
        raise ValueError("Check must name exactly one catalog entry.")
    return checks


def diagnosis(c: Check) -> Assessment:
    if c["mode"] == "live":
        return (
            "blocked",
            "Live checks are disabled",
            "Obtain separate authorization and a live verification plan.",
        )
    missing: list[str] = []
    needs = list(c.get("requires", []))
    if c["scope"] != "control":
        needs.extend(["git", "unshare"])
    for tool in set(needs):
        if tool == "yaml":
            if importlib.util.find_spec("yaml") is None:
                missing.append("PyYAML for this Python")
        elif not shutil.which(tool):
            missing.append(tool)
    if missing:
        return (
            "blocked",
            "Missing " + ", ".join(sorted(missing)),
            "Provide these prerequisites and retry doctor.",
        )
    if (
        c["scope"] != "control"
        and subprocess.run(["unshare", "-nr", "true"], capture_output=True).returncode
    ):
        return (
            "blocked",
            "Network isolation unavailable",
            "Use a Linux host supporting unshare -nr.",
        )
    return (
        "available",
        "Local prerequisites present",
        "bin/verify-agentworks run --check " + c["id"],
    )


def coverage(rows: list[Result]) -> Coverage:
    def count(items: list[Result], planned: int) -> Counts:
        states = Counter(item["state"] for item in items)
        completed = states["passed"] + states["failed"]
        return Counts(
            planned=planned,
            selected=len(items),
            completed=completed,
            passed=states["passed"],
            outstanding=planned - completed,
            states=dict(states),
        )

    planned = Counter(c["scope"] for c in catalog().values())
    totals: Coverage = {
        scope: count([r for r in rows if r["scope"] == scope], n) for scope, n in planned.items()
    }
    totals["product"] = count(
        [r for r in rows if r["scope"] != "control"], planned.total() - planned["control"]
    )
    totals["all"] = count(rows, planned.total())
    totals["modes"] = {
        mode: dict(Counter(r["state"] for r in rows if r["mode"] == mode))
        for mode in ("local", "simulation", "live")
    }
    return totals


def index(args: Namespace) -> Report:
    selection = query(args)
    rows: list[Result] = []
    for c in select(selection):
        state, reason, action = (
            ("listed", c["action"], "bin/verify-agentworks doctor --check " + c["id"])
            if args.command != "doctor"
            else diagnosis(c)
        )
        rows.append({**c, "state": state, "reason": reason, "next_action": action})
    return Report(
        state="diagnosis" if not args.command else args.command,
        skill=SKILL,
        selection=selection,
        coverage=coverage(rows),
        results=rows,
        authority="Read-only local diagnosis",
        next_action=QUICK,
        pending_decisions=HUMAN,
        reason="No tests started." if rows else "No matching check.",
    )
