"""Public verification interface."""

import argparse
import json
import os
import sys
from typing import cast

from .selection import Counts, Report, exact, index, query
from .session import session


def readable(data: Report) -> str:
    lines = [f"{data['state']} • {data['reason']}", data["authority"]]
    lines.append(
        "Selection  " + (json.dumps(data["selection"]) if data["selection"] else "catalog")
    )
    if "run" in data and "owner" in data and "mode" in data and "evidence" in data:
        lines.append(
            f"Run {data['run']} · owner {data['owner']} · {data['mode']} · {data['evidence']}"
        )
    if timing := data.get("timing"):
        lines.append(f"Last execution  {timing['seconds']}s elapsed, {timing['cpu_seconds']}s CPU")
    for key, counts in data["coverage"].items():
        if key != "modes":
            c = cast(Counts, counts)
            lines.append(
                f"{key}  {c['passed']} passed, {c['completed']} completed, "
                f"{c['selected']} selected, {c['outstanding']} outstanding of {c['planned']}"
            )
    if rerun := data.get("rerun"):
        lines.append("New run after authorization  " + rerun)
    if fixtures := data.get("simulation_fixtures"):
        lines.append(
            f"Simulation fixtures  {fixtures['executed']} executed, {fixtures['reused']} reused"
        )
    for row in data["results"]:
        lines.extend(
            [
                f"{row['id']} · {row['group']} step {row['step']} · {row['mode']} · {row['guide']}",
                f"  {row['state']}  {row['reason']}",
                f"  {row.get('next_action', '')}",
            ]
        )
        if "attempts" in row:
            lines.append("  Expected  " + row["expected"])
            if substitutions := row.get("substitutions"):
                lines.append("  Simulated  " + ", ".join(substitutions))
            for observation in row.get("observations", []):
                lines.append("  Observed  " + json.dumps(observation))
            if reviewer_path := row.get("reviewer_path"):
                lines.append("  Reviewer only  " + reviewer_path)
            for assessment in row.get("assessments", []):
                lines.append(
                    "  Assessment  " + assessment["proof"] + " " + str(assessment["matched"])
                )
            for attempt in row["attempts"]:
                lines.append(
                    f"  Attempt {attempt['attempt']} {attempt['state']} "
                    + attempt.get("proof", attempt.get("assignment_path", ""))
                )
        else:
            lines.extend(
                [
                    "  " + ", ".join(row["interfaces"]),
                    "  " + row["start"],
                    "  " + row["expected"],
                    "  " + row["forbidden"],
                    "  " + (row["proof"] or ""),
                ]
            )
    lines.append("Remaining resources  " + (", ".join(data.get("remaining", [])) or "none"))
    lines.append("Pending human decisions")
    return "\n".join(lines + data["pending_decisions"] + [data["next_action"]])


def main() -> None:
    previous = os.umask(0o077)
    try:
        dispatch()
    finally:
        os.umask(previous)


def dispatch() -> None:
    parser = argparse.ArgumentParser(allow_abbrev=False)
    parser.add_argument(
        "command",
        nargs="?",
        choices=["list", "doctor", "run", "status", "resume", "review", "cleanup", "report"],
    )
    parser.add_argument("run", nargs="?")
    choice = parser.add_mutually_exclusive_group()
    for name in ("check", "search", "feature", "group"):
        choice.add_argument("--" + name, action="append" if name == "check" else "store")
    choice.add_argument("--suite", choices=["isolated", "full"])
    parser.add_argument("--verdicts")
    parser.add_argument("--assignment")
    parser.add_argument("--evidence")
    parser.add_argument("--org-root")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args()
    if args.org_root is not None and (not args.org_root or args.command not in ("run", "resume")):
        parser.error("Use --org-root PATH only for an isolated execution.")
    if args.check:
        if not all(args.check):
            parser.error("Supply nonempty check IDs.")
        if len(args.check) == 1:
            args.check = args.check[0]
        elif args.command != "run" or args.org_root:
            parser.error("Repeated --check requires a new run with synthetic inputs.")
    if args.command in ("run", "resume") and not args.check:
        parser.error("Only --check ID can start an isolated check.")
    try:
        if args.command in ("run", "resume"):
            exact(query(args))
        result = index(args) if args.command in (None, "list", "doctor") else session(args)
    except (ValueError, OSError, KeyError) as error:
        reason = (
            str(error)
            if type(error) is ValueError
            else "Cannot read or write the selected private records."
        )
        print(json.dumps(dict(state="blocked", reason=reason)) if args.json else reason)
        sys.exit(2)
    print(json.dumps(result) if args.json else readable(result))
