"""Keep the private ownership record until gateway and engine cleanup is certain."""

import json
import re
import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Any
from uuid import UUID


def retired(box: Path) -> str:
    owner, log = box / "owner", box / "events.jsonl"
    if (
        box.is_symlink()
        or not re.fullmatch("aw-[0-9a-f]{16}", box.name)
        or any(
            child.is_symlink() or not child.is_file() or child.stat().st_nlink != 1
            for child in box.iterdir()
        )
        or not re.fullmatch("[a-f0-9]{32}", owner.read_text())
    ):
        raise ValueError
    records: list[dict[str, Any]] = [json.loads(line) for line in log.read_text().splitlines()]
    if len(records) < 3:
        raise ValueError
    identity = records[0]["id"]
    if (
        not isinstance(identity, str)
        or str(UUID(identity)) != identity
        or any(entry["id"] != identity for entry in records)
        or records[0]["event"] != "created"
        or any(entry["event"] != "verified" for entry in records[1:-2])
        or [entry["event"] for entry in records[-2:]] != ["deleting", "absent"]
    ):
        raise ValueError
    return identity


def confirmed(directory: Path, name: str, identity: str) -> bool:
    """Use the same absence evidence as stop, even if the worker missed its final event."""
    try:
        return (
            not directory.is_symlink()
            and re.fullmatch("aw-[0-9a-f]{16}", name) is not None
            and retired(directory / name) == identity
        )
    except (OSError, KeyError, TypeError, ValueError):
        return False


def unresolved(directory: Path, observed: set[str]) -> list[str]:
    """List unconfirmed reservations with no observed launch."""
    if directory.is_symlink() or not directory.exists():
        return []
    names = []
    for box in directory.iterdir():
        if box.name in observed or not re.fullmatch("aw-[0-9a-f]{16}", box.name):
            continue
        try:
            retired(box)
        except (OSError, KeyError, TypeError, ValueError):
            names.append(box.name)
    return sorted(names)


def require_retirement(directory: Path, database: Path) -> None:
    """Under the exclusive lease, check both interrupted creates and observed starts."""
    try:
        if directory.is_symlink() or database.is_symlink():
            raise ValueError
        # Creation can fail after the request was sent but before any run event.
        boxes = (
            {box.name: retired(box) for box in directory.iterdir()} if directory.exists() else {}
        )
        if database.exists():
            with closing(sqlite3.connect(f"{database.as_uri()}?mode=ro", uri=True)) as db:
                for (raw,) in db.execute("SELECT event FROM events WHERE category='observations'"):
                    event = json.loads(raw)
                    if (
                        event["kind"] in ("sandbox", "retired")
                        and boxes[event["name"]] != event["sandbox"]
                    ):
                        raise ValueError
    except (OSError, sqlite3.Error, KeyError, TypeError, ValueError):
        raise ValueError(
            "OpenShell sandbox retirement uncertain. Preserve the ownership records and reconcile the gateway and engine."
        ) from None
