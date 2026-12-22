"""Durable local assignments. Only a stopped writer's isolated fixtures may be retried."""

from __future__ import annotations

import fcntl
import hashlib
import os
import re
import secrets
import shutil
import subprocess
import sys
from argparse import Namespace
from contextlib import suppress
from pathlib import Path
from typing import TYPE_CHECKING, TextIO, TypedDict, cast

from . import isolation, staging
from .controls import fixtures
from .metrics import Timer
from .records import (
    ROOT,
    SKILL,
    Attempt,
    Check,
    FixtureObservation,
    Result,
    SavedOutcome,
    assess,
    catalog,
    now,
    read,
    read_object,
    write,
)
from .selection import AUTHORITY, HUMAN, Counts, Query, Report, coverage, diagnosis, exact, query

if TYPE_CHECKING:
    from tools.organization import Verified


class Run(TypedDict):
    version: int
    run: str
    selection: Query
    created: str
    candidate: str
    inputs: str
    checks: list[Check]
    owner: int
    authority: str
    skill: str
    python: str
    dependencies: dict[str, str]
    mode: str


class Outcomes(TypedDict):
    run_sha256: str
    finished: str
    results: dict[str, SavedOutcome]


def candidate() -> str | None:
    revision = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip()
    if subprocess.check_output(
        ["git", "--no-optional-locks", "status", "--porcelain", "--untracked-files=normal"],
        cwd=ROOT,
    ):
        return None
    return revision


def dependencies(checks: list[Check]) -> dict[str, str]:
    tools = {name for check in checks for name in check.get("requires", [])}
    versions = {"uv.lock": checksum(ROOT / "uv.lock")}
    for name in tools | {"unshare"}:
        source = shutil.which(name)
        versions[name] = checksum(Path(source)) if source else "unavailable"
    return versions


def create(args: Namespace, base: Path, verified: Verified | None) -> Path:
    selection = query(args)
    checks = exact(selection)
    revision = candidate()
    if not revision:
        raise ValueError("Use a clean checkout of the candidate commit.")
    root = base / secrets.token_hex(12)
    root.mkdir(parents=True)
    run = Run(
        version=1,
        run=root.name,
        selection=selection,
        created=now(),
        candidate=revision,
        inputs=staging.identity(verified),
        checks=checks,
        owner=os.getuid(),
        authority=AUTHORITY,
        skill=SKILL,
        python=sys.version.split()[0],
        dependencies=dependencies(checks),
        mode="isolated",
    )
    write(root / "run.json", run)
    return root


def checksum(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def history(root: Path, group: str) -> list[Path]:
    return sorted(
        (p for p in (root / group).glob("*") if p.name.isdigit()), key=lambda p: int(p.name)
    )


def perform(
    root: Path, run: Run, group: str, checks: list[Check], lock: TextIO, verified: Verified | None
) -> None:
    run_sha256 = checksum(root / "run.json")
    attempt = max((int(p.name) for p in history(root, group)), default=0) + 1
    path = root / group / str(attempt)
    task = dict(
        run=root.name,
        owner=run["owner"],
        assignment=group,
        attempt=attempt,
        authority=AUTHORITY,
        skill=SKILL,
        started=now(),
        checks=checks,
    )
    write(path / "assignment.json", task)
    outcomes: dict[str, SavedOutcome] = {}
    runnable: list[Check] = []
    # Batches have the same Git-only prerequisites and share one network namespace.
    state, reason, action = diagnosis(checks[0])
    for check in checks:
        key = check["id"]
        if state == "blocked":
            outcomes[key] = SavedOutcome(state=state, reason=reason, next_action=action)
        elif check["scope"] == "control":
            outcomes[key] = fixtures.prepare(root, check)
        else:
            runnable.append(check)
    if runnable:
        write(path / "work.json", dict(task, checks=runnable))
        try:
            code = isolation.launch(
                root, group, path / "work.json", lock, run["candidate"], verified
            )
            for check in runnable:
                key = check["id"]
                artifact = root / check["group"] / str(attempt) / (key + ".json")
                if artifact.is_file():
                    state, reason, action = assess(root, root.name, check, attempt)
                    outcomes[key] = SavedOutcome(
                        state=state,
                        reason=reason,
                        next_action=action,
                        proof=str(artifact.relative_to(root)),
                        sha256=checksum(artifact),
                    )
                else:
                    outcomes[key] = SavedOutcome(
                        state="blocked" if code else "unrun",
                        reason="Worker failed or earlier prerequisite stopped execution",
                        next_action="Start a new run for unrun checks."
                        if len(checks) > 1
                        else "Check isolation, then resume the assignment.",
                    )
                    code = 0
        finally:
            isolation.reclaim(root, group)
    for name in {check["group"] for check in checks}:
        results = {c["id"]: outcomes[c["id"]] for c in checks if c["group"] == name}
        write(
            root / name / str(attempt) / "outcomes.json",
            dict(run_sha256=run_sha256, finished=now(), results=results),
        )


def inspect(root: Path, check: Check, run: Run, stale: bool) -> Result:
    key, group = check["id"], check["group"]
    attempts: list[Attempt] = []
    for path in history(root, group):
        try:
            saved = cast(Outcomes, read_object(path / "outcomes.json"))
            stale |= saved.get("run_sha256") != checksum(root / "run.json")
            item = saved["results"][key]
            attempts.append({**item, "attempt": int(path.name), "finished": saved["finished"]})
        except (OSError, KeyError, ValueError, TypeError):
            attempts.append(
                Attempt(
                    attempt=int(path.name),
                    state="missing",
                    reason="Incomplete attempt",
                    next_action="Check ownership and start a new run for interrupted checks."
                    if len(run["checks"]) > 1
                    else "Check ownership and resume this isolated assignment.",
                )
            )
    latest = (
        attempts[-1].copy() if attempts else Attempt(state="unrun", attempt=0, reason="Not started")
    )
    if stale:
        latest.update(
            state="stale",
            reason="Candidate, inputs, dependencies or catalog changed",
            next_action="Start a new run.",
        )
    elif latest["state"] in ("passed", "partial") and not {"proof", "sha256"} <= latest.keys():
        latest.update(
            state="missing", reason="No supporting observation", next_action="Repeat in isolation."
        )
    elif "proof" in latest:
        number = latest["attempt"]
        state, reason, action = assess(root, root.name, check, number)
        file = root / group / str(number) / (key + ".json")
        if state != "missing" and (not file.exists() or checksum(file) != latest.get("sha256")):
            state, reason, action = (
                "conflicting",
                "Supporting record changed",
                "Recover original observations.",
            )
        latest.update(state=state, reason=reason, next_action=action)
    row: Result = {
        **check,
        "assignment": group,
        "attempts": attempts,
        **latest,
        "proof_requirement": check["proof"],
        "proof": latest.get("proof"),
    }
    if not stale and "assignment_path" in latest and check["scope"] == "control":
        fixtures.assess(root, row)
    if (
        check["area"] == "simulations"
        and "proof" in latest
        and latest["state"] not in ("stale", "conflicting", "missing")
    ):
        path = root / group / str(latest["attempt"]) / (key + ".json")
        data = read_object(path)["observation"]
        if "variants" in data:
            row["substitutions"] = data["simulated"]
            row["observations"] = [
                FixtureObservation(
                    fixture=v["fixture"],
                    origin_check=v["origin_check"],
                    reused=v["reused"],
                    counts=v.get("counts"),
                )
                for v in data["variants"]
            ]
    return row


def report(root: Path, run: Run, assignment: str | None, active: bool = False) -> Report:
    current = catalog()
    stale = not run["candidate"] or candidate() != run["candidate"]
    stale |= run.get("python") != sys.version.split()[0] or run.get("dependencies") != dependencies(
        [current[c["id"]] for c in run["checks"] if c["id"] in current]
    )
    results = [
        inspect(root, check, run, stale or current.get(check["id"]) != check)
        for check in run["checks"]
        if not assignment or check["group"] == assignment
    ]
    counts = coverage(results)
    remaining = sorted(
        {
            str(isolation.workspace(root, r["group"]))
            for r in results
            if isolation.workspace(root, r["group"]).exists()
        }
    )
    total = cast(Counts, counts["all"])
    complete = total["passed"] == total["planned"] and not remaining
    result = cast(
        Report,
        dict(
            {k: v for k, v in run.items() if k != "checks"},
            evidence=str(root),
            assignment=assignment,
            coverage=counts,
            results=results,
            remaining=remaining,
            state="running" if active else "complete" if complete else "incomplete",
            reason=f"{total['selected']} selected, {total['passed']} supported passes of {total['planned']} planned checks.",
            pending_decisions=HUMAN,
            next_action="Inspect individual results and outstanding decisions.",
        ),
    )
    result["rerun"] = (
        "bin/verify-agentworks run"
        + "".join(" --check " + c["id"] for c in run["checks"])
        + (' --org-root "${ORG_ROOT:?}"' if run["inputs"] != "synthetic" else "")
        + " --json"
    )
    observations = [v for row in results for v in row.get("observations", [])]
    if observations:
        reused = sum(v["reused"] for v in observations)
        result["simulation_fixtures"] = dict(executed=len(observations) - reused, reused=reused)
    # A later status or regenerated report describes the last execution.
    with suppress(OSError, ValueError):
        match read(root / "report.json"):
            case {"timing": {"seconds": float(wall), "cpu_seconds": float(cpu)}}:
                result["timing"] = dict(seconds=wall, cpu_seconds=cpu)
            case _:
                pass
    return result


def session(args: Namespace) -> Report:
    timer = Timer()
    base = Path(
        args.evidence
        or os.environ.get(
            "AGENTWORKS_EVIDENCE", str(Path.home() / ".local/state/agentworks/verification")
        )
    ).resolve()
    if base.is_relative_to(ROOT):
        raise ValueError("Keep proof outside the checkout")
    if args.verdicts and args.command != "review":
        raise ValueError("Use review with --verdicts.")
    if args.command not in ("run", "resume") and query(args):
        raise ValueError("Use --assignment GROUP to narrow an existing run.")
    if isinstance(args.check, list) and (args.command != "run" or args.org_root):
        raise ValueError("A batch requires a new run with synthetic inputs.")
    verified = None
    if args.command == "run":
        if args.run or args.assignment:
            raise ValueError("A new run takes a selection only.")
        verified = staging.inputs(args.org_root)
        root = create(args, base, verified)
    elif not args.run or not re.fullmatch("[0-9a-f]{24}", args.run):
        raise ValueError("Supply the saved run ID.")
    else:
        root = base / args.run
    if root.is_symlink() or root.stat().st_uid != os.getuid() or root.stat().st_mode & 0o077:
        raise ValueError("Require a private proof directory owned by this user.")
    run = cast(Run, read(root / "run.json"))
    if run["run"] != root.name or run["owner"] != os.getuid():
        raise ValueError("Run or owner mismatch.")
    if args.command in ("run", "resume"):
        if (
            args.assignment
            or run["selection"] != query(args)
            or run["checks"] != exact(query(args))
        ):
            raise ValueError("Run must match the requested IDs and the current catalog.")
        if args.command == "resume":
            verified = staging.inputs(args.org_root)
        if run.get("inputs") != staging.identity(verified):
            raise ValueError("Use the same input selection to resume.")
        if (
            run["candidate"] != candidate()
            or run.get("python") != sys.version.split()[0]
            or run.get("dependencies") != dependencies(run["checks"])
        ):
            raise ValueError(
                "Candidate or dependencies changed. Retain the evidence and start a new run."
            )
    groups: dict[str, list[Check]] = {}
    for c in run["checks"]:
        if not re.fullmatch("[a-z0-9_.-]+", c["id"]) or not re.fullmatch(
            "[a-z0-9][a-z0-9_-]*", c["group"]
        ):
            raise ValueError("Invalid assignment or check ID.")
        if not args.assignment or c["group"] == args.assignment:
            groups.setdefault(c["group"], []).append(c)
    if not groups:
        raise ValueError("Unknown assignment in this run.")
    with (root / "run.json").open() as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return report(root, run, args.assignment, active=True)
        if args.verdicts:
            fixtures.submit(root, report(root, run, args.assignment)["results"], args.verdicts)
        elif args.command in ("status", "review"):
            return report(root, run, args.assignment)
        if args.command in ("resume", "cleanup"):
            for group in groups:
                isolation.reclaim(root, group)
        if args.command in ("run", "resume"):
            checks = run["checks"]
            group = checks[0]["group"]
            if args.command == "resume":
                (row,) = report(root, run, group)["results"]
                if row["state"] not in ("missing", "blocked", "unrun") or row["scope"] == "control":
                    raise ValueError("Only interrupted or blocked product checks can resume.")
            perform(root, run, group, checks, lock, verified)
        combined = report(root, run, None)
        if args.command in ("run", "resume"):
            combined["timing"] = timer.elapsed()
        write(root / "report.json", combined)
        from .cli import readable

        (root / "report.txt").write_text(readable(combined) + "\n")
        if read(root / "report.json") != combined or not (root / "report.txt").read_text():
            raise ValueError("Cannot reopen saved report.")
        return report(root, run, args.assignment) if args.assignment else combined
