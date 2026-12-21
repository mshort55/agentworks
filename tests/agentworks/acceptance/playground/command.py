"""Explicit, least-scope Playground coordination independent of Automated setup."""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from argparse import Namespace

    from agentworks.contracts import JsonObject
import argparse
import json
import os
import re
import subprocess
import sys
from hashlib import sha256
from pathlib import Path
from secrets import token_bytes
from uuid import uuid4

from .claims import SCENARIOS, STEPS, update
from .github import API, REPO, current_checks, gh, identity, load, provision, pulls, require, save


def inspection(record: JsonObject) -> dict[str, JsonObject]:
    results: dict[str, JsonObject] = {}
    for name, item in record.get("assignments", {}).items():
        if name in SCENARIOS and item.get("pr"):
            found = pulls(record, item)
            if found["head"] != item["head"]:
                found["state"] = "stale"
            elif item["state"] == "verified":
                current_checks(found["head"])
            results[name] = found
    return results


def execute(args: Namespace) -> JsonObject:
    key = Path(args.session)
    if args.operation == "session" and not key.exists():
        with key.open("xb") as out:
            out.write(token_bytes(32))
    require(
        not key.is_symlink()
        and key.is_file()
        and key.stat().st_uid == os.getuid()
        and not key.stat().st_mode & 0o077
        and key.stat().st_size == 32,
        "Use a private session file.",
    )
    args.owner = sha256(key.read_bytes()).hexdigest()
    if args.operation == "session":
        return dict(state="local", owner=args.owner)
    require(args.authorize == REPO, "Obtain separate live permission for " + REPO)
    require(
        re.fullmatch("[a-f0-9]{40}", args.candidate or ""), "Pin the qualified checkout commit."
    )
    require(args.qualified, "Require independent isolated qualification first.")
    repo = identity(args.operation == "setup")
    if args.operation == "inspect":
        current, _ = load()
        return dict(state="inspect-only", reservation=current, current=inspection(current))
    start = provision(repo)
    if args.operation == "setup":
        return dict(state="ready", repository=REPO, start=start)
    current, sha = load()
    if args.operation == "acquire":
        if current and not current.get("released"):
            return dict(state="inspect-only", reservation=current)
        branch = "acceptance/" + args.run_id
        require(
            args.run_id not in current.get("used", [])
            and not gh(API + "/git/ref/heads/" + branch, optional=True),
            "Use a fresh acceptance ID.",
        )
        current = dict(
            start=start,
            run=args.run_id,
            repo=repo["id"],
            attempt=uuid4().hex,
            candidate=args.candidate,
            only=args.only,
            used=[*current.get("used", []), args.run_id],
            base=branch,
            version=1,
            lead=args.owner,
            assignments={},
        )
        state = "reserved"
    else:
        require(
            current
            and current["repo"] == repo["id"]
            and current["candidate"] == args.candidate
            and current["start"] == start,
            "Check repository and fixture identity.",
        )
        if args.operation == "release":
            require(
                not any(v.get("state") == "stale" for v in inspection(current).values()),
                "Stale PRs. Recheck before release.",
            )
        update(args, current)
        current["version"] += 1
        state = "updated"
    if save(current, sha):
        return dict(state=state, reservation=current)
    return dict(state="inspect-only", reservation=load()[0])


def main(argv: list[str]) -> None:
    parser = argparse.ArgumentParser(prog="verify-agentworks playground")
    parser.add_argument(
        "operation",
        choices=[
            "session",
            "setup",
            "acquire",
            "inspect",
            "assign",
            "prepare",
            "decision",
            "recover",
            "guard",
            "sync",
            "finish",
            "stop",
            "release",
        ],
    )
    parser.add_argument("--session", required=True)
    parser.add_argument("--run-id")
    parser.add_argument("--authorize")
    parser.add_argument("--candidate")
    parser.add_argument("--only", choices=SCENARIOS)
    for name in ("assignment", "attempt", "writer", "readback", "subject", "revision"):
        parser.add_argument("--" + name)
    parser.add_argument("--checkpoint", choices=STEPS)
    parser.add_argument("--qualified", action="store_true")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    try:
        if args.operation != "session":
            require(
                re.fullmatch("[a-zA-Z0-9_-]{1,64}", args.run_id or ""), "Supply an opaque --run-id."
            )
        if args.writer:
            require(
                re.fullmatch("[a-f0-9]{64}", args.writer),
                "Use the owner ID from playground session.",
            )
        result = execute(args)
    except (ValueError, OSError, KeyError, TypeError, IndexError, subprocess.TimeoutExpired) as exc:
        reason = (
            str(exc)
            if type(exc) is ValueError
            else "Cannot verify private records. Reconcile before retry."
        )
        result = dict(state="blocked", reason=reason)
    print(json.dumps(result, indent=None if args.json else 2))
    if result["state"] == "blocked":
        sys.exit(2)
