"""Assess required pytest checks using fresh monitor records."""

import argparse
import hashlib
import json
import os
import re
import secrets
import shlex
import subprocess
import sys
import tomllib
from pathlib import Path
from typing import Any, cast

import pytest

from tools.pytest_monitor import candidate

type Record = dict[str, Any]


def digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def identity(inputs: list[str]) -> Record:
    revision = candidate(Path.cwd())
    if revision == "unavailable":
        raise ValueError("Use the root of a Git checkout.")
    paths = subprocess.check_output(
        ["git", "ls-files", "-z", "--cached", "--others", "--exclude-standard"]
    )
    tree = hashlib.sha256()
    for name in sorted(paths.split(b"\0")[:-1]):
        path = Path(os.fsdecode(name))
        tree.update(name + b"\0")
        if path.is_symlink():
            tree.update(b"link" + os.readlink(name))
        elif path.exists():
            tree.update(str(path.stat().st_mode).encode() + digest(path).encode())
        tree.update(b"\0")
    return dict(
        candidate=revision,
        tree=tree.hexdigest(),
        inputs={f: digest(Path(f)) for f in inputs},
        dependencies=dict(
            lock=digest(Path("uv.lock")), python=sys.version, pytest=pytest.__version__
        ),
    )


def produce(path: Path, required: list[str], *options: str) -> tuple[int, list[Record]]:
    command = [
        sys.executable,
        "-m",
        "pytest",
        "-c",
        "pyproject.toml",
        "-q",
        "-p",
        "tools.pytest_monitor",
        "--verification-record",
        str(path),
        *options,
        *required,
    ]
    code = subprocess.run(command).returncode
    rows: list[Record] = []
    try:
        with path.open() as stream:
            for line in stream:
                row: object = json.loads(line)
                if not isinstance(row, dict):
                    raise ValueError
                observation = cast(Record, row)
                if observation.get("record") != path.name:
                    raise ValueError
                rows.append(observation)
    except (ValueError, OSError):
        rows.append(dict(incomplete=True))
    return code, rows


def execute(path: Path, required: list[str], expected: list[str], revision: str) -> Record:
    code, rows = produce(path, required)
    first, last = (rows[0], rows[-1]) if rows else ({}, {})
    selected = next((r["selected"] for r in rows if "selected" in r), list[str]())
    cases = [r for r in rows if isinstance(r.get("case"), str)]
    completed = {r["case"]: r.get("outcome") for r in cases}
    passed = (
        code == last.get("exitstatus") == 0
        and revision == first.get("candidate") == last.get("candidate")
        and selected == expected == list(completed)
        and len(cases) == len(rows) - 2 == len(expected) == last.get("completed")
        and all(r.get("outcome") == "passed" and r.get("execution") is not None for r in cases)
    )
    return dict(
        exit=code,
        record=path.name,
        completed=completed,
        selected=selected,
        passed=passed,
        missing=[c for c in expected if c not in completed],
    )


def includes(selection: str, case: str) -> bool:
    name = case.partition(" --case-digest")[0]
    return name == selection or name.startswith((selection + "/", selection + "::"))


def redirected(path: Path) -> bool:
    # Inspect components from the root before descending, even for loops.
    return (
        any(parent.is_symlink() for parent in reversed(path.parents))
        or path.is_symlink()
        or any(child.is_symlink() for child in path.rglob("*"))
    )


def check_pytest_config() -> None:
    # Preview and execution would both miss files hidden by collection options.
    project = tomllib.loads(Path("pyproject.toml").read_text())
    try:
        config = project["tool"]["pytest"]
        options = config["ini_options"]
    except (KeyError, TypeError):
        raise ValueError("Expected pytest configuration in pyproject.toml.") from None
    allowed = ("", "--import-mode=importlib -p no:cacheprovider")
    if (
        config.keys() != {"ini_options"}
        or not isinstance(options, dict)
        or options.keys() - {"testpaths", "pythonpath", "addopts"}
        or cast(Record, options).get("addopts", "") not in allowed
    ):
        raise ValueError("Unreviewed pytest options in pyproject.toml.")


def unique_plan_fields(pairs: list[tuple[str, object]]) -> dict[str, object]:
    fields = dict(pairs)
    if len(fields) != len(pairs):
        raise ValueError("Duplicate key in release plan.")
    return fields


def scope(args: argparse.Namespace) -> Record:
    if args.release:
        if args.input or args.require or args.optional:
            raise ValueError("Use only the reviewed release scope.")
        raw = args.release.read_bytes()
        parsed: object = json.loads(raw, object_pairs_hook=unique_plan_fields)
        if not isinstance(parsed, dict):
            raise ValueError("Expected a release plan.")
        reviewed = cast(Record, parsed)
        lists = ("required", "release_checks", "models", "providers")
        if (
            set(reviewed) != {"candidate", "inputs", *lists}
            or any(
                not isinstance(reviewed[key], list)
                or any(not isinstance(name, str) or not name.strip() for name in reviewed[key])
                for key in lists
            )
            or not reviewed["release_checks"]
            or not isinstance(reviewed["inputs"], dict)
            or not reviewed["inputs"]
        ):
            raise ValueError("Incomplete release scope.")
        missing = {"tests/unit", "tests/fast", "tests/connected"}.difference(reviewed["required"])
        if missing:
            raise ValueError(f"Missing required release suites: {', '.join(sorted(missing))}.")
        reviewed["plan"] = hashlib.sha256(raw).hexdigest()
    else:
        reviewed = dict(required=args.require, release_checks=[], inputs=args.input, plan=None)
    groups: list[str] = reviewed["required"] + reviewed["release_checks"]
    if not groups or any(
        not re.fullmatch(r"tests/\w+(?:/\w+)*(?:\.py(?:::\w+)*)?", g)
        for g in groups + args.optional
    ):
        raise ValueError("Require a tests path or public case name.")
    if any(
        "::" in path or not any(includes(group, path) and group != path for group in groups)
        for path in args.optional
    ):
        raise ValueError(
            "Optional exclusions must be files or directories within a required group."
        )
    for i, group in enumerate(groups):
        if any(includes(other, group) or includes(group, other) for other in groups[:i]):
            raise ValueError("Select distinct requirements, including separate release checks.")
        if args.release:
            path = Path(group.partition("::")[0])
            if redirected(path):
                raise ValueError(f"Unexpected redirected release requirement: {group}.")
    check_pytest_config()
    current = identity(list(cast(list[str] | dict[str, str], reviewed["inputs"])))
    if (args.clean or args.release) and current["candidate"].endswith("+dirty"):
        raise ValueError("Use a clean candidate.")
    if args.release and any(current[k] != reviewed[k] for k in ("candidate", "inputs")):
        raise ValueError("Candidate or reviewed inputs changed.")
    return reviewed | current | dict(optional=args.optional)


def rerun(args: argparse.Namespace) -> str:
    cmd = ["uv", "run", "--locked", "python", "-m", "tools.verification"]
    if args.release:
        cmd.extend(["--release", str(args.release)])
    else:
        if args.clean:
            cmd.append("--clean")
        for key in ("require", "optional", "input"):
            for value in getattr(args, key):
                cmd.extend(["--" + key, value])
    return shlex.join(cmd) + ' --evidence "$(mktemp -d)/proof"'


def save(evidence: Path, report: Record) -> None:
    temp = evidence / "report.tmp"
    temp.write_text(json.dumps(report, indent=2) + "\n")
    temp.replace(evidence / "report.json")


def verify(args: argparse.Namespace, evidence: Path, report: Record) -> None:
    if os.environ.get("PYTEST_ADDOPTS", "").strip():
        raise ValueError("Unset PYTEST_ADDOPTS before verifying the reviewed selection.")
    before = scope(args)
    unknowns = {k: before[k] for k in ("providers", "models") if before.get(k)}
    report.update(
        before,
        unknowns=unknowns,
        authority="Local pytest only. No hosted, model or acceptance credit.",
    )
    groups: list[str] = before["required"] + before["release_checks"]
    selection = groups + ["--ignore=" + path for path in args.optional]
    run = secrets.token_hex(12)
    report["run"] = run
    save(evidence, report)
    code, preview = produce(evidence / f"{run}-selection.jsonl", selection, "--collect-only")
    expected: list[str] = (
        preview[0]["selected"]
        if not code
        and len(preview) == 1
        and preview[0].get("candidate") == before["candidate"]
        and "selected" in preview[0]
        else []
    )
    empty = [group for group in groups if not any(includes(group, c) for c in expected)]
    report.update(expected=expected, empty=empty)
    if empty:
        report.update(state="unmet", reason="Empty or incomplete required selection.")
        return
    if before != scope(args):
        report.update(state="stale")
        return
    for attempt in range(1, 3 if args.diagnostic_retry else 2):
        save(evidence, report)
        result = execute(
            evidence / f"{run}-{attempt}.jsonl", selection, expected, before["candidate"]
        )
        report["attempts"].append(result)
        if before != scope(args):
            report.update(state="stale")
            return
        if attempt == 1:
            report.update(state="passed" if result["passed"] else "unmet")
        if result["passed"]:
            break
    if unknowns:
        report.update(state="unmet", reason="Missing separately authorized live evidence.")
        print("Unresolved obligations", json.dumps(unknowns))


def main() -> int:
    parser = argparse.ArgumentParser(allow_abbrev=False)
    parser.add_argument("--evidence", type=Path, required=True)
    parser.add_argument("--diagnostic-retry", action="store_true")
    parser.add_argument("--clean", action="store_true")
    parser.add_argument("--release", type=Path)
    for key in ("input", "optional", "require"):
        parser.add_argument("--" + key, action="append", default=[])
    args = parser.parse_args()
    evidence: Path = args.evidence.resolve()
    if evidence.is_relative_to(Path.cwd()) or evidence.exists():
        parser.error("Choose a fresh private evidence directory outside the checkout.")
    evidence.mkdir(mode=0o700, parents=True)
    report: Record = dict(state="incomplete", attempts=[], rerun=rerun(args))
    try:
        verify(args, evidence, report)
    except ValueError as error:
        report.update(
            state="blocked",
            reason=str(error) if type(error) is ValueError else "Invalid proof or plan.",
        )
    except (OSError, subprocess.CalledProcessError):
        report.update(state="blocked", reason="Cannot read candidate, inputs or proof.")
    save(evidence, report)
    for attempt in report["attempts"]:
        print(
            f"{len(attempt['completed'])} completed, {len(attempt['selected'])} selected, {len(attempt['missing'])} missing"
        )
    print(report["state"], report.get("reason", ""), evidence / "report.json")
    print(report["rerun"])
    return int(report["state"] != "passed")


if __name__ == "__main__":
    os.umask(0o077)
    sys.exit(main())
