"""Run the full import graph. Only existing migration debt has an allowance."""

import json
import subprocess
import tomllib
from pathlib import Path
from typing import TypedDict

from tools import ROOT
from tools.imports import IMPORTED_PATHS

BASELINE = ROOT / "tools/typing-baseline.toml"


def check_scope() -> None:
    config = tomllib.loads((ROOT / "pyproject.toml").read_text())["tool"]
    if config["pyright"]["typeCheckingMode"] != "strict":
        raise ValueError("Strict Pyright is required for first-party Python.")
    exclusions = set(IMPORTED_PATHS)
    if set(config["ruff"]["extend-exclude"]) != exclusions:
        raise ValueError("Sync Ruff extend-exclude with tools.imports.IMPORTED_PATHS.")
    generated = {".build", ".scratch", ".venv", "**/.git", "**/__pycache__", "**/node_modules"}
    if set(config["pyright"]["exclude"]) != exclusions | generated:
        raise ValueError("Sync Pyright exclude with tools.imports.IMPORTED_PATHS.")


class Finding(TypedDict):
    file: str
    message: str
    range: dict[str, dict[str, int]]
    severity: str


class Report(TypedDict):
    generalDiagnostics: list[Finding]
    summary: dict[str, int]


type Findings = dict[str, list[str]]


def diagnostics(root: Path, command: list[str]) -> tuple[str, int]:
    process = subprocess.run(command, cwd=root, text=True, stdout=subprocess.PIPE)
    # Both tools use 1 for findings and higher codes for invocation failures.
    if process.returncode not in (0, 1):
        process.check_returncode()
    return process.stdout, process.returncode


def pyright(root: Path) -> tuple[int, Findings]:
    # Explicit paths include .pyw files and launchers. Use the same discovery and
    # force-exclude rules as the lint and format steps. Pyright cannot read notebooks.
    files = subprocess.check_output(
        ["ruff", "check", "--show-files", "."], cwd=root, text=True
    ).splitlines()
    sources = [path for path in files if not path.endswith(".ipynb")]
    output, status = diagnostics(root, ["pyright", "--outputjson", *sources])
    report: Report = json.loads(output)
    errors: Findings = {}
    for error in report["generalDiagnostics"]:
        if error["severity"] != "error":
            continue
        path = str(Path(error["file"]).relative_to(root))
        line = error["range"]["start"]["line"] + 1
        errors.setdefault(path, []).append(f"{path}:{line}: {error['message']}")
    summary = report["summary"]
    if status != bool(errors) or summary["errorCount"] != sum(map(len, errors.values())):
        raise ValueError("Unexpected Pyright result. Check the raw Pyright output.")
    if not sources or summary["filesAnalyzed"] != len(sources):
        raise ValueError("Pyright did not analyze every first-party Python source.")
    return len(sources), errors


def annotations(root: Path) -> Findings:
    missing: Findings = {}
    command = ["ruff", "check", "--select", "ANN2", "--output-format", "json", "."]
    output, status = diagnostics(root, command)
    for item in json.loads(output):
        path = str(Path(item["filename"]).relative_to(root))
        line = item["location"]["row"]
        missing.setdefault(path, []).append(f"{path}:{line}: {item['code']} {item['message']}")
    if status != bool(missing):
        raise ValueError("Unexpected Ruff result. Check the raw Ruff output.")
    return missing


def compare(tool: str, findings: Findings, allowed: dict[str, int]) -> bool:
    ok = True
    for path in sorted(findings.keys() | allowed.keys()):
        messages = findings.get(path, [])
        count = len(messages)
        previous = allowed.get(path, 0)
        if count > previous:
            print(*messages, sep="\n")
            print(f"{path} exceeds the {tool} limit of {previous} with {count} findings.")
            ok = False
        elif count < previous:
            print(f"Lower {tool} for {path} to {count} in {BASELINE.name}. Remove zero entries.")
            ok = False
    return ok


def check(root: Path, *, strict: bool) -> bool:
    limits: dict[str, dict[str, int]] = {} if strict else tomllib.loads(BASELINE.read_text())
    files, errors = pyright(root)
    missing = annotations(root)
    typed = compare("pyright", errors, limits.get("pyright", {}))
    annotated = compare("returns", missing, limits.get("returns", {}))
    print(
        f"Strict Pyright checked {files} files. "
        f"{sum(map(len, errors.values()))} type errors and "
        f"{sum(map(len, missing.values()))} missing return annotations "
        f"across {len(errors.keys() | missing.keys())} files."
    )
    return typed and annotated
