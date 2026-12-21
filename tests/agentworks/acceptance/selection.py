# Adapted for agentworks from the Apache-2.0 verification tools. See NOTICE.
"""Selection, read-only diagnosis and one count per check."""

import importlib.util
import json
import shutil
import subprocess
from collections import Counter

from .records import SKILL, catalog

SCOPES = ("original", "setup", "interaction", "journey", "control")
QUICK = "bin/verify-agentworks list --json"
AUTHORITY = "Controlled fixtures only. No live service access or external changes."
HUMAN = [
    "Separate live authorization and product approvals",
    "Notification receipt and offline operation",
    "Two-developer isolation",
    "Inspect four current PRs and merge one Guided PR",
]


def query(args):
    for key in ("check", "group", "feature", "suite", "search"):
        if getattr(args, key):
            return {key: getattr(args, key)}
    return {}


def select(selection):
    def matches(c):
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


def exact(selection):
    if set(selection) != {"check"}:
        raise ValueError("Execution requires one exact --check ID.")
    checks = select(selection)
    if len(checks) != 1 or checks[0]["id"] != selection["check"]:
        raise ValueError("Check must name exactly one catalog entry.")
    return checks


def diagnosis(c):
    if c["mode"] == "live":
        return (
            "blocked",
            "Live checks are disabled",
            "Obtain separate authorization and a live verification plan.",
        )
    missing = []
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


def coverage(rows):
    def count(items, planned):
        states = Counter(item["state"] for item in items)
        completed = states["passed"] + states["failed"]
        return dict(
            planned=planned,
            selected=len(items),
            completed=completed,
            passed=states["passed"],
            outstanding=planned - completed,
            states=dict(states),
        )

    planned = Counter(c["scope"] for c in catalog().values())
    totals = {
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


def index(args):
    selection = query(args)
    rows = []
    for c in select(selection):
        state, reason, action = (
            ("listed", c["action"], "bin/verify-agentworks doctor --check " + c["id"])
            if args.command != "doctor"
            else diagnosis(c)
        )
        rows.append(dict(c, state=state, reason=reason, next_action=action))
    return dict(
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
