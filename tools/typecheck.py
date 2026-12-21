"""Check every first-party Python source discovered by Ruff."""

import json
import subprocess
import tomllib
from pathlib import Path
from typing import TypedDict

from tools import ROOT
from tools.imports import IMPORTED_PATHS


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


def check(root: Path, *, warnings: bool = False) -> bool:
    # Explicit paths include .pyw files and launchers. Use the same discovery and
    # force-exclude rules as lint and format. Pyright cannot read notebooks.
    files = subprocess.check_output(
        ["ruff", "check", "--show-files", "."], cwd=root, text=True
    ).splitlines()
    sources = [path for path in files if not path.endswith(".ipynb")]
    if not sources:
        raise ValueError("No first-party Python sources found.")
    command = ["pyright", "--outputjson"]
    if warnings:
        command.append("--warnings")
    process = subprocess.run([*command, *sources], cwd=root, text=True, stdout=subprocess.PIPE)
    if process.returncode not in (0, 1):
        process.check_returncode()
    report: Report = json.loads(process.stdout)
    for finding in report["generalDiagnostics"]:
        path = Path(finding["file"]).relative_to(root)
        start = finding["range"]["start"]
        print(
            f"{path}:{start['line'] + 1}:{start['character'] + 1}: {finding['severity']}: {finding['message']}"
        )
    summary = report["summary"]
    if summary["filesAnalyzed"] != len(sources):
        raise ValueError("Pyright did not analyze every first-party Python source.")
    print(
        f"Strict Pyright checked {len(sources)} files. {summary['errorCount']} errors, {summary['warningCount']} warnings."
    )
    return (
        process.returncode == 0
        and summary["errorCount"] == 0
        and (not warnings or summary["warningCount"] == 0)
    )
