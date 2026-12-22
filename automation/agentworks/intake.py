"""The laptop and Actions apply the same format-independent checks."""

import base64
import json
import re
import subprocess
from collections.abc import Mapping
from hashlib import sha256
from typing import NotRequired, TypedDict, TypeGuard, cast


class Playground(TypedDict):
    run: str
    scenario: str
    base: str


class Selection(TypedDict):
    files: dict[str, str]
    plans: list[str]
    targets: list[str]
    playground: NotRequired[Playground]
    tickets: NotRequired[str]


def _mapping(value: object) -> TypeGuard[dict[str, object]]:
    return isinstance(value, dict)


def strings(value: object) -> TypeGuard[list[str]]:
    return isinstance(value, list) and all(
        isinstance(item, str) for item in cast(list[object], value)
    )


PLAYGROUND = ""
PLAYGROUND_PROJECT = ""


def jira_project(value: object) -> bool:
    return isinstance(value, str) and bool(re.fullmatch("[A-Z][A-Z0-9_]*", value))


def identifier(selection: Mapping[str, object]) -> str:
    files, plans, targets = selection["files"], selection["plans"], selection["targets"]
    if not _mapping(files) or not strings(plans) or not plans or not set(plans) <= files.keys():
        raise ValueError("Select at least one approved plan file")
    for path, encoded in files.items():
        if not path or not isinstance(encoded, str):
            raise ValueError("Invalid selected file")
        base64.b64decode(encoded, validate=True)
    if not strings(targets) or not targets:
        raise ValueError("Supply a target repository")
    for target in targets:
        if not re.fullmatch(r"[\w-]+/[\w.-]+", target, re.ASCII) or target.split("/")[1] in (
            ".",
            "..",
        ):
            raise ValueError("Use --target OWNER/REPOSITORY")
    if PLAYGROUND.lower() in [target.lower() for target in targets] or "playground" in selection:
        scope = selection.get("playground")
        if (
            not PLAYGROUND
            or not jira_project(PLAYGROUND_PROJECT)
            or targets != [PLAYGROUND]
            or not _mapping(scope)
            or set(scope) != {"run", "scenario", "base"}
            or not isinstance(scope["run"], str)
            or not re.fullmatch("[a-zA-Z0-9_-]{1,100}", scope["run"])
            or scope["scenario"] not in ("automated-api", "automated-ui")
            or not isinstance(scope["base"], str)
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


def validation_id(selection: Mapping[str, object], release: str) -> str:
    return sha256(f"validate:{release}:{identifier(selection)}".encode()).hexdigest()


def reservation(key: str, delivery: bool) -> dict[str, str]:
    identity = "run" if delivery else "validation"
    return {identity: key, "stage": "queued", "status": "queued"}


def matching_receipt(record: object, key: str, pin: str, delivery: bool) -> bool:
    if record == reservation(key, delivery):
        return True
    return (
        _mapping(record)
        and record.get("run") == key
        and record.get("release") == pin
        and bool(record.get("stage"))
        and record["stage"] != "queued"
        and record.get("delivery_enabled") is delivery
        and (delivery or record.get("validation") == key)
    )


def initial_validation(
    previous: object,
    run: str,
    delivery: bool,
    release: str,
    revision: str,
    url: str,
    selection: Selection,
) -> dict[str, object] | None:
    """Only the exact reservation permits a first validation claim."""
    if previous != reservation(run, delivery):
        return None
    return dict(
        run=run,
        url=url,
        revision=revision,
        release=release,
        stage="validate",
        delivery_enabled=delivery,
        status="running",
        history=[],
        files=list(selection["files"]),
        plans=selection["plans"],
        targets=selection["targets"],
    )
