# Adapted for agentworks from the Apache-2.0 verification tools. See NOTICE.
"""Private, versioned evidence and the shared catalog."""

import json
import re
import secrets
from datetime import UTC
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
SKILL = ".agents/skills/verify-agentworks/SKILL.md"


def read(path):
    return json.loads(path.read_text())


def write(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix("." + secrets.token_hex(6))
    tmp.write_text(json.dumps(data, indent=2, sort_keys=True) + "\n")
    tmp.replace(path)


def catalog():
    checks = {}
    for path in sorted(HERE.glob("*/catalog.json")):
        for item in read(path):
            if not re.fullmatch("[a-z][a-z0-9_.-]+", item["id"]) or not re.fullmatch(
                "[a-z0-9][a-z0-9_-]*", item["group"]
            ):
                raise ValueError("Invalid catalog identity")
            if item["id"] in checks:
                raise ValueError("Duplicate check " + item["id"])
            checks[item["id"]] = dict(item, area=path.parent.name)
    return checks


def now():
    from datetime import datetime

    return datetime.now(UTC).isoformat()


def assess(root, run, check, attempt):
    from importlib import import_module

    proof = f"{check['group']}/{attempt}/{check['id']}.json"
    remedy = "Recover the original proof or rerun in isolation."
    try:
        record = read(root / proof)
        if record["check"] != check or record["run"] != run or record["attempt"] != attempt:
            return "conflicting", "Proof belongs to another selection or attempt", remedy
        observation = record["observation"]
        if "error" in observation:
            return "blocked", f"{observation['error']} at {observation['source']}", remedy
        driver = import_module(f"acceptance.{check['area']}.driver")
        state, reason, action = driver.review(check, observation)
        if check["mode"] == "live" and state == "passed":
            return "unrun", "Rehearsal only. " + reason, "Obtain separate live approval."
        return state, reason, action
    except (ValueError, KeyError, IndexError, OSError, TypeError):
        return "missing", "Missing or incomplete supporting observation in " + proof, remedy
