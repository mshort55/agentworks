"""Report in-process pytest line and branch coverage relative to a Git tree."""

import argparse
import json
import re
import subprocess
import tempfile
from pathlib import Path
from typing import TypedDict

import coverage
import pytest

from tools.imports import IMPORTED_PATHS


class FileCoverage(TypedDict):
    executed_lines: list[int]
    missing_lines: list[int]
    executed_branches: list[tuple[int, int]]
    missing_branches: list[tuple[int, int]]


def git(*args: str) -> str:
    return subprocess.check_output(["git", "--literal-pathspecs", *args], text=True)


def changes(base: str, path: str) -> set[int]:
    diff = git("diff", "--no-ext-diff", "--no-textconv", "--no-renames", "-U0", base, "--", path)
    lines: set[int] = set()
    for start, length in re.findall(r"^@@ -\d+(?:,\d+)? \+(\d+)(?:,(\d+))? @@", diff, re.M):
        lines.update(range(int(start), int(start) + int(length or 1)))
    return lines


def report(base: str, untracked: set[str], files: dict[str, FileCoverage]) -> None:
    changed = set(git("diff", "--no-renames", "--name-only", "-z", base, "--").split("\0"))
    changed.update(untracked)
    lines = total = branches = exits = 0
    for path in sorted(changed.intersection(files)):
        data = files[path]
        patch = (
            set(data["executed_lines"] + data["missing_lines"])
            if path in untracked
            else changes(base, path)
        )
        covered = patch.intersection(data["executed_lines"])
        missing = patch.intersection(data["missing_lines"])
        hit = [arc for arc in data["executed_branches"] if arc[0] in patch]
        missed = [arc for arc in data["missing_branches"] if arc[0] in patch]
        lines += len(covered)
        total += len(covered) + len(missing)
        branches += len(hit)
        exits += len(hit) + len(missed)
        print(f"{path} missing changed lines {sorted(missing)}, branches {missed}")
    print(f"Changed lines {lines}/{total}, branches {branches}/{exits}")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("base", help="base revision or tree")
    parser.add_argument("pytest_args", nargs=argparse.REMAINDER)
    args = parser.parse_args()
    base = git("rev-parse", "--verify", "--end-of-options", args.base + "^{tree}").strip()
    roots = ("--", "automation", "tools", "skills", "bin")
    untracked = set(git("ls-files", "-zo", "--exclude-standard", *roots).split("\0"))
    paths = [
        path
        for path in sorted(untracked.union(git("ls-files", "-z", *roots).split("\0")))
        if (path.endswith(".py") or path in {"bin/agentworks", "bin/verify-agentworks"})
        and not any(path.startswith(root + "/") for root in IMPORTED_PATHS)
        and Path(path).is_file()
        and not Path(path).is_symlink()
    ]
    cov = coverage.Coverage(branch=True, data_file=None, config_file=False, include=paths)
    with cov.collect():
        status = pytest.main(args.pytest_args)
    with tempfile.TemporaryDirectory() as tmp:
        output = Path(tmp) / "coverage.json"
        cov.json_report(morfs=paths, outfile=str(output))
        data = json.loads(output.read_bytes())
    totals = data["totals"]
    print(
        f"Overall lines {totals['covered_lines']}/{totals['num_statements']}, "
        f"branches {totals['covered_branches']}/{totals['num_branches']}"
    )
    report(base, untracked, data["files"])
    return status


if __name__ == "__main__":
    raise SystemExit(main())
