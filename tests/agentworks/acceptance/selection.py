"""Selection, read-only diagnosis and one count per check."""

import importlib.util
import json
import shutil
import subprocess
import unittest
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


type Query = dict[str, str | list[str]]
type Coverage = dict[str, Counts | dict[str, dict[str, int]]]


class Report(TypedDict):
    state: str
    reason: str
    authority: str
    selection: Query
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
    rerun: NotRequired[str]
    simulation_fixtures: NotRequired[dict[str, int]]
    timing: NotRequired[dict[str, float]]


def query(args: Namespace) -> Query:
    for key in ("check", "group", "feature", "suite", "search"):
        if getattr(args, key):
            return {key: getattr(args, key)}
    return {}


def select(selection: Query) -> list[Check]:
    def matches(c: Check) -> bool:
        if "search" in selection:
            return str(selection["search"]).casefold() in json.dumps(c).casefold()
        if "check" in selection:
            return c["id"] == selection["check"]
        if "feature" in selection:
            return str(selection["feature"]) in c["features"]
        if "group" in selection:
            return c["group"] == selection["group"]
        return selection.get("suite") != "isolated" or c["mode"] != "live"

    checks = [c for c in catalog().values() if matches(c)]
    return sorted(
        checks,
        key=lambda c: (SCOPES.index(c["scope"]), c.get("position", 0), c["group"], c["step"]),
    )


# Preflight catalog entries without importing any test code on the host.
DELIVERY = {
    "test_factory.Factory",
    "test_delivery.Delivery",
    "test_roles.Roles",
    "test_checks.Checks",
    "test_controls.SetupAlerts",
    "test_controls.Recovery",
    "test_controls.Decisions",
    "test_controls.LaterReview",
    "test_controls.Revisions",
    "test_controls.AlertFailures",
    "test_controls.DirectReview",
    "test_controls.RevisionRecovery",
    "test_controls.SupersededAlert",
    "test_parallel.Parallel",
    "test_upgrade.Upgrade",
    "test_transfer.Transfer",
}


def delivery(name: str) -> tuple[str, str, str]:
    module, cls, test = name.rsplit(".", 2)
    if f"{module}.{cls}" not in DELIVERY or not test.startswith("test_") or not test.isidentifier():
        raise ValueError("Expected an exact synthetic delivery method")
    return module, cls, test


def method(name: str) -> unittest.TestCase:
    module, cls, test = delivery(name)
    from test_factory import FactoryFixture

    fixture = getattr(importlib.import_module(module), cls, None)
    if not isinstance(fixture, type) or not issubclass(fixture, FactoryFixture):
        raise ValueError("Only disposable delivery fixtures can share a worker")
    if test not in vars(fixture) or not callable(vars(fixture)[test]):
        raise ValueError("Unknown delivery method")
    case = fixture(test)
    if case.id() != name:
        raise ValueError("Unexpected test identity")
    return case


def simulation(check: Check, *, staged: bool = True) -> Check:
    fixtures = check.get("fixtures", [])
    if (
        check["area"] != "simulations"
        or check["mode"] != "simulation"
        or check["scope"] not in ("original", "interaction")
        or check.get("requires") != ["git"]
        or not fixtures
    ):
        raise ValueError("Expected a controlled, Git-only delivery simulation")
    for name in fixtures:
        if staged:
            method(name)
        else:
            delivery(name)
    return check


def exact(selection: Query) -> list[Check]:
    if set(selection) != {"check"}:
        raise ValueError("Execution requires exact --check IDs.")
    requested = selection["check"]
    ids = [requested] if isinstance(requested, str) else requested
    current = catalog()
    if not ids or len(set(ids)) != len(ids) or any(key not in current for key in ids):
        raise ValueError("Supply distinct, exact catalog IDs.")
    checks = [current[key] for key in ids]
    if len(checks) > 1:
        for check in checks:
            simulation(check, staged=False)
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
