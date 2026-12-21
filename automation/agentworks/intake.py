"""The laptop and Actions apply the same format-independent checks."""

import base64
import json
import re
import subprocess
from hashlib import sha256

PLAYGROUND = ""
PLAYGROUND_PROJECT = ""


def jira_project(value):
    return isinstance(value, str) and bool(re.fullmatch("[A-Z][A-Z0-9_]*", value))


def identifier(selection):
    files, plans, targets = (selection[name] for name in ("files", "plans", "targets"))
    if (
        not isinstance(files, dict)
        or not isinstance(plans, list)
        or not plans
        or not set(plans) <= files.keys()
    ):
        raise ValueError("Select at least one approved plan file")
    for path, encoded in files.items():
        if not path or not isinstance(encoded, str):
            raise ValueError("Invalid selected file")
        base64.b64decode(encoded, validate=True)
    if not isinstance(targets, list) or not targets:
        raise ValueError("Supply a target repository")
    for target in targets:
        if not re.fullmatch(r"[\w-]+/[\w.-]+", target, re.ASCII) or target.split("/")[1] in (
            ".",
            "..",
        ):
            raise ValueError("Use --target OWNER/REPOSITORY")
    if PLAYGROUND.lower() in [target.lower() for target in targets] or "playground" in selection:
        scope = selection.get("playground", {})
        if (
            not PLAYGROUND
            or not jira_project(PLAYGROUND_PROJECT)
            or targets != [PLAYGROUND]
            or not isinstance(scope, dict)
            or set(scope) != {"run", "scenario", "base"}
            or not isinstance(scope["run"], str)
            or not re.fullmatch("[a-zA-Z0-9_-]{1,100}", scope["run"])
            or scope["scenario"] not in ("automated-api", "automated-ui")
            or scope["base"] != "acceptance/" + scope["run"]
            or subprocess.run(
                ["git", "check-ref-format", "refs/heads/" + scope["base"]], capture_output=True
            ).returncode
        ):
            raise ValueError(
                "Select only the Playground with --playground-run ID, "
                "--scenario automated-api or automated-ui and --base BRANCH"
            )
    return sha256(json.dumps(selection, sort_keys=True).encode()).hexdigest()


def validation_id(selection, release):
    return sha256(f"validate:{release}:{identifier(selection)}".encode()).hexdigest()


def reservation(key, delivery):
    identity = "run" if delivery else "validation"
    return {identity: key, "stage": "queued", "status": "queued"}


def matching_receipt(record, key, pin, delivery):
    if record == reservation(key, delivery):
        return True
    return (
        isinstance(record, dict)
        and record.get("run") == key
        and record.get("release") == pin
        and record.get("stage")
        and record["stage"] != "queued"
        and record.get("delivery_enabled") is delivery
        and (delivery or record.get("validation") == key)
    )
