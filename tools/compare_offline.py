"""Compare one change on fresh pairs of scripted, offline Codex sessions."""

import argparse
import json
import os
import secrets
import shutil
import subprocess
import time
from dataclasses import asdict
from pathlib import Path
from typing import Any

from tools import debug_evaluation, local_codex
from tools.comparison import Arm, Attempt, plan, summarize
from tools.evaluation import Assessment
from tools.guided_comparison import guided
from tools.local_codex import Setting


def check_catalog(root: Path, settings: set[Setting]) -> None:
    client = shutil.which("codex")
    if not client:
        raise ValueError("Expected standalone Codex")
    raw = subprocess.check_output(
        [client, "debug", "models", "--bundled"],
        cwd=root,
        env=dict(HOME=str(root), PATH=os.defpath),
        timeout=5,
    )
    supported = {
        Setting(m["slug"], level["effort"])
        for m in json.loads(raw)["models"]
        for level in m["supported_reasoning_levels"]
    }
    if settings - supported:
        raise ValueError(f"Unsupported bundled settings: {settings - supported}")


def debug(root: Path, arm: Arm, task: str) -> tuple[Attempt, dict[str, Any]]:
    started = time.monotonic()
    result = debug_evaluation.run(
        root, "repair", 30, plan=task, prompt=arm.prompt, setting=arm.worker
    )
    before = result["before"]
    if "status" in result:
        writes = tuple(result["writes"])
        assessment = Assessment(result["outcome"], writes, (result["status"],))
    else:
        assessment = Assessment(**result["assessment"])
        writes = tuple(result["observed"]["writes"]["events"])
    attempt = Attempt(assessment, result["feedback"], time.monotonic() - started, prohibited=writes)
    turns = result.pop("turns", [])
    for turn in turns:
        turn["role"] = "debugger"
    inputs = dict(
        commit=before["commit"],
        digest=before["digest"],
        attempts=before["attempts"],
        client=turns[0]["client"] if turns else None,
        deadline=30,
        approval="repair locally",
    )
    return attempt, dict(inputs=inputs, turns=turns, evidence=result)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--scripted", required=True, choices=["debug", "guided"])
    parser.add_argument(
        "--change", required=True, choices=["prompt", "model", "reviewer-model", "reviewer-effort"]
    )
    parser.add_argument("--repeats", type=int, default=1)
    parser.add_argument("directory", type=Path)
    args = parser.parse_args()
    if args.repeats < 1:
        parser.error("Choose a positive repetition count")
    schedule = plan(args.change, args.repeats)
    exercise = debug if args.scripted == "debug" else guided
    if exercise is debug and args.change.startswith("reviewer"):
        parser.error("The Guided exercise includes a reviewer")
    local_codex.isolate()
    root = args.directory.resolve()
    root.mkdir(mode=0o700)
    check_catalog(root, {setting for arm in schedule[0] for setting in (arm.worker, arm.reviewer)})
    totals: dict[str, list[Attempt]] = {"base": [], "variant": []}
    pairs: list[dict[str, Any]] = []
    for i, pair in enumerate(schedule, start=1):
        task = f"Deliver {secrets.token_hex(8)} for review.\n"
        rows: list[dict[str, Any]] = []
        for arm in pair:
            label = "base" if arm == Arm() else "variant"
            path = root / f"{i}-{label}"
            path.mkdir(mode=0o700)
            started = time.monotonic()
            try:
                attempt, detail = exercise(path, arm, task)
            except (OSError, ValueError, subprocess.SubprocessError) as exc:
                attempt = Attempt(
                    Assessment("unverified", missing=(str(exc),)), None, time.monotonic() - started
                )
                detail = dict(inputs=None, turns=[])
            row = dict(label=label, configuration=asdict(arm), **asdict(attempt), **detail)
            (path / "attempt.json").write_text(json.dumps(row))
            rows.append(row)
            totals[label].append(attempt)
        confirmed = all(
            len(row["turns"]) == 2
            and all(
                "requested" in turn and turn.get("observed_requests") == [turn["requested"]] * 2
                for turn in row["turns"]
            )
            for row in rows
        )
        matched = confirmed and rows[0]["inputs"] == rows[1]["inputs"]
        pairs.append(dict(attempts=rows, matched=matched, requests_confirmed=confirmed))
    report = dict(
        mode="scripted",
        comparison="unverified",
        reason="Controlled replies only. No independent model attribution or inference.",
        matched_pairs=sum(p["matched"] for p in pairs),
        scenario=args.scripted,
        change=args.change,
        pairs=pairs,
        totals={k: summarize(v) for k, v in totals.items()},
    )
    (root / "report.json").write_text(json.dumps(report, indent=2))
    print(json.dumps(report))


if __name__ == "__main__":
    main()
